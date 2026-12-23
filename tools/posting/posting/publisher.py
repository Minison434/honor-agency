"""run --once: расписание, журнал состояний и отправка в Graph.

Площадка (post, platform) ведётся по журналу. Окончательные состояния: done, blocked, skipped.
"""

import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from posting.config import Refusal
from posting.graph import GraphError, Graph, fetch_public, pause_minutes, read_token
from posting.journal import Journal
from posting.plan import load_plan, approval_state, norm_caption, KYIV
from posting.status import atomic_write, kyiv

ORDER = ("facebook", "instagram")
FINAL_EVENTS = ("done", "blocked", "skipped")
SEND_EVENTS = ("intent", "container", "publish_intent", "done")
NOT_COUNTED = ("rate", "token", "stop")
LATE = timedelta(hours=6)
GAP = timedelta(hours=3)
SEARCH_BACK = timedelta(minutes=10)
RECENT = timedelta(days=30)
POLL_SECONDS = 60
MAX_POLLS = 5
SUB_NOT_READY = (2207027, 2207008)
ID_RE_TEXT = r"^[0-9]+(?:_[0-9]+)?$"
REUSED_TEXT = ("ВНИМАНИЕ: id {} уже использован в журнале ({}), "
               "этот пост не будет опубликован, дайте новый id")


class Halt(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code
        self.text = text


class St:
    def __init__(self, kind, cid=None, ts=None):
        self.kind = kind   # fresh | ig_intent | fb_intent | container | publish | final
        self.cid = cid
        self.ts = ts


def parse_iso(value):
    return datetime.fromisoformat(value)


def parse_meta(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def platforms_of(post):
    return [p for p in ORDER if p in post.platforms]


def key_records(recs, pid, plat):
    return [r for r in recs if r.get("post") == pid and r.get("platform") == plat]


def state_of(key, plat):
    tail = []
    for r in key:
        e = r["event"]
        if e == "failed":
            tail = []
        elif e in ("intent", "container", "publish_intent") or e in FINAL_EVENTS:
            tail.append(r)
    if not tail:
        return St("fresh")
    if any(r["event"] in FINAL_EVENTS for r in tail):
        return St("final")
    intents = [r for r in tail if r["event"] == "intent"]
    ts = parse_iso(intents[-1]["ts"]) if intents else None
    last = tail[-1]["event"]
    if last == "intent":
        return St("fb_intent" if plat == "facebook" else "ig_intent", None, ts)
    if last == "container":
        return St("container", tail[-1]["container"], ts)
    if last == "publish_intent":
        return St("publish", tail[-1]["container"], ts)
    return St("final")


def streak(recs, pid, plat):
    """Подряд идущие failed (кроме rate/token/stop) на паре (пост, площадка); done прерывает."""
    n = 0
    for r in reversed(recs):
        if r.get("post") != pid or r.get("platform") != plat:
            continue
        if r["event"] == "done":
            break
        if r["event"] == "failed" and r.get("reason") not in NOT_COUNTED:
            n += 1
    return n


def find_post(items, caption, text_key, time_key, since):
    want = norm_caption(caption)
    for it in items:
        if not isinstance(it, dict):
            continue
        text = it.get(text_key)
        if not isinstance(text, str):
            text = ""
        if norm_caption(text) != want:
            continue
        when = parse_meta(it.get(time_key))
        if when is None or (since is not None and when < since):
            continue
        return it
    return None


def _data(resp):
    data = resp.get("data")
    if not isinstance(data, list):
        raise GraphError("ambiguous", "поле data не список")
    return data


def _id_of(resp, keys):
    for k in keys:
        v = resp.get(k)
        if isinstance(v, str) and re.match(ID_RE_TEXT, v):
            return v
    raise GraphError("ambiguous", "ответ без id")


def pick_image(images):
    if not isinstance(images, list):
        return None
    best = None
    for it in images:
        if not isinstance(it, dict):
            continue
        src, w = it.get("source"), it.get("width")
        if not isinstance(src, str) or not src.startswith("https://"):
            continue
        if not isinstance(w, int) or isinstance(w, bool):
            continue
        if best is None or w > best[0]:
            best = (w, src)
    return best[1] if best else None


class Ctx:
    def __init__(self, cfg, plan, journal, graph, deps):
        self.cfg = cfg
        self.plan = plan
        self.j = journal
        self.g = graph
        self.now = deps["now"]
        self.sleep = deps["sleep"]
        self.fetch = deps["fetch"]
        self.out = deps["out"]
        self.notified = False

    def recs(self):
        return self.j.records()

    def ev(self, post, plat, event, **kw):
        rec = {"post": post.id, "platform": plat, "event": event,
               "caption_sha256": post.caption_sha256, "sha256": post.sha256}
        rec.update({k: v for k, v in kw.items() if v is not None})
        if event in ("blocked", "skipped"):
            self.notified = True
        return self.j.append(rec)


# --- паузы, STOP, ошибки ---

def stop_present(cfg):
    return any(os.path.exists(os.path.join(d, "STOP")) for d in (cfg.dir, cfg.data_dir))


def pause_path(cfg):
    return os.path.join(cfg.data_dir, "pause_until")


def write_pause(ctx, minutes):
    until = ctx.now() + timedelta(minutes=minutes)
    atomic_write(pause_path(ctx.cfg), until.astimezone(timezone.utc).isoformat(timespec="seconds"))


def read_pause(cfg, now):
    path = pause_path(cfg)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            until = parse_iso(f.read().strip())
    except (OSError, ValueError):
        raise Refusal("pause_until повреждён") from None
    return until if until > now else None


def check_stop(ctx, post, plat):
    """Перед каждым POST. Записанный intent закрываем failed(stop): POST не было."""
    if stop_present(ctx.cfg):
        ctx.ev(post, plat, "failed", reason="stop")
        raise Halt(0, "STOP: POST не отправлен")


def graph_halt(ctx, e):
    if e.kind == "rate":
        write_pause(ctx, pause_minutes(e))
        raise Halt(0, "лимит Meta: пауза")
    if e.kind == "token":
        raise Halt(1, "токен отклонён Meta (код {})".format(e.code))
    raise Halt(0, "ответ Meta неясен, повтор в следующем запуске")


def record_post_error(ctx, post, plat, e, container=None):
    """Определённая ошибка POST: failed. rate/token — ещё и останов запуска."""
    ctx.ev(post, plat, "failed", reason=e.kind, code=e.code, subcode=e.subcode,
           container=container)
    if e.kind == "rate":
        write_pause(ctx, pause_minutes(e))
        raise Halt(0, "лимит Meta: пауза")
    if e.kind == "token":
        raise Halt(1, "токен отклонён Meta (код {})".format(e.code))


def search_or_halt(ctx, post, plat, since):
    try:
        if plat == "facebook":
            items = _data(ctx.g.get("{}/feed".format(ctx.cfg.page_id),
                                    {"fields": "message,created_time", "limit": "50"}))
            return find_post(items, post.caption, "message", "created_time", since)
        items = _data(ctx.g.get("{}/media".format(ctx.cfg.ig_user_id),
                                {"fields": "caption,timestamp", "limit": "50"}))
        return find_post(items, post.caption, "caption", "timestamp", since)
    except GraphError as e:
        graph_halt(ctx, e)


# --- Facebook ---

def resolve_fb(ctx, post, since, final):
    plat = "facebook"
    hit = search_or_halt(ctx, post, plat, since - SEARCH_BACK)
    if hit is not None:
        ctx.ev(post, plat, "done", object_id=str(hit.get("id")), reason="found")
        return
    if final:
        ctx.ev(post, plat, "blocked", reason="unclear")
        return
    raise Halt(0, "публикация неясна, проверю в следующем запуске")


def fb_send(ctx, post):
    plat = "facebook"
    intent = ctx.ev(post, plat, "intent")
    check_stop(ctx, post, plat)
    try:
        resp = ctx.g.post("{}/photos".format(ctx.cfg.page_id),
                          {"caption": post.caption, "published": "true"},
                          file=("source", "post.jpg", post.image))
        oid = _id_of(resp, ("post_id", "id"))
    except GraphError as e:
        if e.kind == "ambiguous":
            resolve_fb(ctx, post, parse_iso(intent["ts"]), final=False)
            return
        record_post_error(ctx, post, plat, e)
        return
    ctx.ev(post, plat, "done", object_id=oid)


# --- Instagram ---

def resolve_by_search(ctx, post, since, final):
    plat = "instagram"
    hit = search_or_halt(ctx, post, plat, since - SEARCH_BACK)
    if hit is not None:
        ctx.ev(post, plat, "done", object_id=str(hit.get("id")), reason="found")
        return
    if final:
        ctx.ev(post, plat, "blocked", reason="unclear")
        return
    raise Halt(0, "публикация неясна, проверю в следующем запуске")


def container_status(ctx, cid):
    try:
        resp = ctx.g.get(cid, {"fields": "status_code"})
    except GraphError as e:
        graph_halt(ctx, e)
    st = resp.get("status_code")
    return st if isinstance(st, str) else ""


def resolve_publish(ctx, post, cid, since, final):
    if container_status(ctx, cid) == "PUBLISHED":
        ctx.ev(post, "instagram", "done", object_id=cid, reason="status")
        return
    resolve_by_search(ctx, post, since, final)


def ig_publish(ctx, post, cid, since):
    plat = "instagram"
    check_stop(ctx, post, plat)
    ctx.ev(post, plat, "publish_intent", container=cid)
    try:
        resp = ctx.g.post("{}/media_publish".format(ctx.cfg.ig_user_id), {"creation_id": cid})
        mid = _id_of(resp, ("id",))
    except GraphError as e:
        if e.subcode in SUB_NOT_READY:
            ctx.ev(post, plat, "failed", reason="definitive", code=e.code,
                   subcode=e.subcode, container=cid)
            return
        if e.kind == "ambiguous":
            resolve_publish(ctx, post, cid, since, final=False)
            return
        record_post_error(ctx, post, plat, e, container=cid)
        return
    ctx.ev(post, plat, "done", object_id=mid)


def ig_after_container(ctx, post, cid, since):
    plat = "instagram"
    polls = 0
    while True:
        st = container_status(ctx, cid)
        if st == "FINISHED":
            break
        if st in ("EXPIRED", "ERROR"):
            ctx.ev(post, plat, "failed", reason=st.lower(), container=cid)
            return
        if st == "PUBLISHED":
            resolve_by_search(ctx, post, since, final=True)
            return
        if st != "IN_PROGRESS":
            raise Halt(0, "неизвестный статус контейнера, проверю позже")
        polls += 1
        if polls >= MAX_POLLS:
            raise Halt(0, "контейнер ещё в обработке, проверю в следующем запуске")
        ctx.sleep(POLL_SECONDS)
    ig_publish(ctx, post, cid, since)


def ig_send(ctx, post):
    plat = "instagram"
    intent = ctx.ev(post, plat, "intent")
    since = parse_iso(intent["ts"])
    if ctx.cfg.ig_image_source == "page_photo":
        check_stop(ctx, post, plat)
        try:
            resp = ctx.g.post("{}/photos".format(ctx.cfg.page_id), {"published": "false"},
                              file=("source", "post.jpg", post.image))
            photo = _id_of(resp, ("id",))
        except GraphError as e:
            if e.kind == "ambiguous":
                graph_halt(ctx, e)
            record_post_error(ctx, post, plat, e)
            return
        try:
            resp = ctx.g.get(photo, {"fields": "images"})
        except GraphError as e:
            if e.kind == "ambiguous":
                graph_halt(ctx, e)
            record_post_error(ctx, post, plat, e)
            return
        url = pick_image(resp.get("images"))
        if url is None:
            ctx.ev(post, plat, "failed", reason="image")
            return
    else:
        url = ctx.cfg.base_url.rstrip("/") + "/" + quote(post.file)
        try:
            data = ctx.fetch(url)
        except Exception:
            raise Halt(0, "base_url: файл не скачался, повтор в следующем запуске") from None
        if hashlib.sha256(data).hexdigest() != post.sha256:
            ctx.ev(post, plat, "failed", reason="image")
            return
    check_stop(ctx, post, plat)
    try:
        resp = ctx.g.post("{}/media".format(ctx.cfg.ig_user_id),
                          {"image_url": url, "caption": post.caption})
        cid = _id_of(resp, ("id",))
    except GraphError as e:
        if e.kind == "ambiguous":
            graph_halt(ctx, e)
        record_post_error(ctx, post, plat, e)
        return
    ctx.ev(post, plat, "container", container=cid)
    ig_after_container(ctx, post, cid, since)


# --- выбор и запуск ---

def start_platform(ctx, post, plat):
    recs = ctx.recs()
    key = key_records(recs, post.id, plat)
    for r in recs:
        if (r["event"] == "done" and r.get("platform") == plat and r.get("post") != post.id
                and r.get("caption_sha256") == post.caption_sha256
                and r.get("sha256") == post.sha256):
            ctx.ev(post, plat, "blocked", reason="дубль")
            return
    if streak(recs, post.id, plat) >= 3:
        ctx.ev(post, plat, "blocked", reason="3 ошибки подряд")
        return
    if not any(r["event"] != "failed" for r in key):
        if search_or_halt(ctx, post, plat, ctx.now() - RECENT) is not None:
            ctx.ev(post, plat, "blocked", reason="уже есть на странице")
            return
    if plat == "facebook":
        fb_send(ctx, post)
    else:
        ig_send(ctx, post)


def reuse_lines(plan, recs):
    """Строки «ВНИМАНИЕ: id ... уже использован» для площадок, где журнал по (id, площадка)
    содержит done/blocked/skipped с другим sha256 или caption_sha256. Без сети, без записи."""
    lines = []
    for post in plan.posts:
        for plat in platforms_of(post):
            used = any(r.get("post") == post.id and r.get("platform") == plat
                       and r.get("event") in FINAL_EVENTS
                       and (r.get("sha256") != post.sha256
                            or r.get("caption_sha256") != post.caption_sha256)
                       for r in recs)
            if used:
                lines.append(REUSED_TEXT.format(post.id, plat))
    return lines


def candidate(plan, recs, now):
    for post in plan.posts:
        if now < post.time or now - post.time > LATE:
            continue
        plats = [p for p in platforms_of(post)
                 if state_of(key_records(recs, post.id, p), p).kind in ("fresh", "ig_intent")]
        if plats:
            return post, plats
    return None


def gap_wait(recs, pid, now):
    last = None
    for r in recs:
        if r.get("post") != pid and r["event"] in SEND_EVENTS:
            t = parse_iso(r["ts"])
            if last is None or t > last:
                last = t
    if last is not None and now - last < GAP:
        return last + GAP
    return None


def run_live(ctx):
    now = ctx.now()
    for post in ctx.plan.posts:
        if now - post.time > LATE:
            for plat in platforms_of(post):
                st = state_of(key_records(ctx.recs(), post.id, plat), plat)
                if st.kind in ("fresh", "ig_intent", "container"):
                    ctx.ev(post, plat, "skipped", reason="опоздание более 6 ч")
    for post in ctx.plan.posts:
        for plat in platforms_of(post):
            st = state_of(key_records(ctx.recs(), post.id, plat), plat)
            if st.kind == "fb_intent":
                resolve_fb(ctx, post, st.ts, final=True)
            elif st.kind == "container":
                ig_after_container(ctx, post, st.cid, st.ts)
            elif st.kind == "publish":
                resolve_publish(ctx, post, st.cid, st.ts, final=True)
    recs = ctx.recs()
    cand = candidate(ctx.plan, recs, now)
    if cand is None:
        return 0, "нечего делать"
    post, plats = cand
    wait = gap_wait(recs, post.id, now)
    if wait is not None:
        return 0, "ждём 3 часа между постами (до {})".format(kyiv(wait))
    for plat in plats:
        start_platform(ctx, post, plat)
    return 0, "обработан пост {}".format(post.id)


def run_dry(ctx):
    """live: false — только печать, без сети, без токена, без записи в журнал."""
    now = ctx.now()
    recs = ctx.recs()
    for post in ctx.plan.posts:
        for plat in platforms_of(post):
            st = state_of(key_records(recs, post.id, plat), plat)
            if st.kind in ("fb_intent", "container", "publish"):
                ctx.out("было бы продолжено: {} {} (незавершённая отправка)".format(post.id, plat))
    cand = candidate(ctx.plan, recs, now)
    if cand is None:
        ctx.out("было бы: нечего публиковать")
        return 0, "сухой режим: нечего делать"
    post, plats = cand
    wait = gap_wait(recs, post.id, now)
    if wait is not None:
        ctx.out("было бы: ждём до {}".format(kyiv(wait)))
        return 0, "сухой режим: ждём 3 часа"
    for plat in plats:
        ctx.out("было бы опубликовано: {} {} (файл {})".format(post.id, plat, post.file))
    return 0, "сухой режим"


def run_once(cfg, deps):
    """Под замком. Возвращает (код, итог, режим). Refusal — наверх."""
    now = deps["now"]()
    mode = "live" if cfg.live else "сухой режим (live: false)"
    if stop_present(cfg):
        return 0, "STOP: выход без сети", mode
    plan = load_plan(cfg)
    state, _info = approval_state(cfg, plan)
    if state != "ok":
        raise Refusal("план не утверждён (approve.json нет или plan_sha256 не совпал)")
    until = read_pause(cfg, now)
    if until is not None:
        return 0, "пауза до {}".format(kyiv(until)), mode
    journal = Journal(cfg.data_dir, now=deps["now"], after_append=deps.get("after_append"))
    ctx = Ctx(cfg, plan, journal, None, deps)
    if not cfg.live:
        code, text = run_dry_safe(ctx)
        return code, text, mode
    token = read_token(cfg.token_file)
    ctx.g = Graph(token, cfg.api_version, cfg.page_id, cfg.ig_user_id,
                  base=deps["graph_base"], opener=deps.get("opener"))
    try:
        try:
            resp = ctx.g.get(cfg.page_id, {"fields": "access_token"})
        except GraphError as e:
            graph_halt(ctx, e)
        page_token = resp.get("access_token")
        if not isinstance(page_token, str) or not page_token:
            raise Halt(0, "Meta не вернула page token, повтор позже")
        ctx.g.use_page_token(page_token)
        code, text = run_live(ctx)
    except Halt as h:
        code, text = h.code, h.text
    if code == 0 and ctx.notified:
        code = 2
    return code, text, mode


def run_dry_safe(ctx):
    try:
        return run_dry(ctx)
    except Halt as h:
        return h.code, h.text


def default_fetch(url):
    return fetch_public(url)
