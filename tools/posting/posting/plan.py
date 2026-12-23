"""plan.json: разбор и проверка (картинки, подписи, JPEG, лимиты), approve.json."""

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from posting.config import Refusal, check_keys, parse_json_strict
from posting.jpeg import JpegError, parse_jpeg

KYIV = ZoneInfo("Europe/Kyiv")
PLATFORMS = ("facebook", "instagram")
PLAN_KEYS = ("facebook_page_id", "instagram_id", "posts")
POST_KEYS = ("id", "time", "platforms", "file", "caption", "sha256", "caption_sha256")
APPROVE_KEYS = ("plan_sha256", "approved_at", "approved_by")
ID_RE = re.compile(r"^[a-z0-9-]+$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
DIGITS_RE = re.compile(r"^[0-9]+$")
MB = 1024 * 1024
IG_MAX_CAPTION = 2200
IG_MAX_TAGS = 30
IG_MAX_MENTIONS = 20
GAP = timedelta(hours=3)


@dataclass
class Post:
    id: str
    time: datetime
    platforms: tuple
    file: str
    caption: str
    sha256: str
    caption_sha256: str
    image: bytes
    width: int
    height: int


@dataclass
class Plan:
    sha256: str
    page_id: str
    ig_id: str
    posts: list


def norm_caption(text):
    """Сравнение подписей: без '@', без \\r, пробелы по краям — убрать."""
    return text.replace("@", "").replace("\r", "").strip()


def read_regular(path, what):
    try:
        st = os.lstat(path)
    except OSError:
        raise Refusal("{}: файл не найден".format(what)) from None
    if not stat.S_ISREG(st.st_mode):
        raise Refusal("{}: нужен обычный файл (симлинк недопустим)".format(what))
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        raise Refusal("{}: не читается".format(what)) from None


def load_plan(cfg):
    raw = read_regular(os.path.join(cfg.plan_dir, "plan.json"), "plan.json")
    obj = parse_json_strict(raw, "plan.json")
    check_keys(obj, PLAN_KEYS, "plan.json")
    fb, ig = obj["facebook_page_id"], obj["instagram_id"]
    if not isinstance(fb, str) or not DIGITS_RE.match(fb):
        raise Refusal("plan.json: facebook_page_id — строка из цифр")
    if not isinstance(ig, str) or not DIGITS_RE.match(ig):
        raise Refusal("plan.json: instagram_id — строка из цифр")
    if not cfg.page_id or fb != cfg.page_id:
        raise Refusal("plan.json: facebook_page_id не совпадает с config.page_id")
    if not cfg.ig_user_id or ig != cfg.ig_user_id:
        raise Refusal("plan.json: instagram_id не совпадает с config.ig_user_id")
    if not isinstance(obj["posts"], list):
        raise Refusal("plan.json: posts должен быть списком")
    posts, ids = [], set()
    for n, p in enumerate(obj["posts"], 1):
        post = _load_post(cfg, p, n)
        if post.id in ids:
            raise Refusal("plan.json: повтор id «{}»".format(post.id))
        ids.add(post.id)
        posts.append(post)
    posts.sort(key=lambda p: p.time)
    return Plan(sha256=hashlib.sha256(raw).hexdigest(), page_id=fb, ig_id=ig, posts=posts)


def _load_post(cfg, p, n):
    check_keys(p, POST_KEYS, "пост #{}".format(n))
    pid = p["id"]
    if not isinstance(pid, str) or not ID_RE.match(pid):
        raise Refusal("пост #{}: id — только a-z, 0-9, дефис".format(n))
    where = "пост «{}»".format(pid)
    t = p["time"]
    if not isinstance(t, str) or not TIME_RE.match(t):
        raise Refusal("{}: time вида «ГГГГ-ММ-ДД ЧЧ:ММ» (Киев)".format(where))
    try:
        when = datetime.strptime(t, "%Y-%m-%d %H:%M").replace(tzinfo=KYIV)
    except ValueError:
        raise Refusal("{}: неверная дата/время".format(where)) from None
    plats = p["platforms"]
    if (not isinstance(plats, list) or not plats or len(set(plats)) != len(plats)
            or any(x not in PLATFORMS for x in plats)):
        raise Refusal("{}: platforms — непустой список из facebook, instagram".format(where))
    fname = p["file"]
    if (not isinstance(fname, str) or fname in ("", ".", "..")
            or os.path.basename(fname) != fname or "\\" in fname):
        raise Refusal("{}: file — только имя файла внутри plan".format(where))
    caption = p["caption"]
    if not isinstance(caption, str):
        raise Refusal("{}: caption должен быть строкой".format(where))
    sha, csha = p["sha256"], p["caption_sha256"]
    if not isinstance(sha, str) or not SHA_RE.match(sha):
        raise Refusal("{}: sha256 картинки — 64 hex".format(where))
    if not isinstance(csha, str) or not SHA_RE.match(csha):
        raise Refusal("{}: caption_sha256 — 64 hex".format(where))
    if hashlib.sha256(caption.encode("utf-8")).hexdigest() != csha:
        raise Refusal("{}: подпись не совпала с caption_sha256".format(where))
    image = read_regular(os.path.join(cfg.plan_dir, fname), where + ": картинка")
    if hashlib.sha256(image).hexdigest() != sha:
        raise Refusal("{}: картинка не совпала с sha256".format(where))
    try:
        w, h = parse_jpeg(image)
    except JpegError as e:
        raise Refusal("{}: {}".format(where, e)) from None
    plats = tuple(plats)
    if "facebook" in plats or ("instagram" in plats and cfg.ig_image_source == "page_photo"):
        limit = 4 * MB
    else:
        limit = 8 * MB
    if len(image) > limit:
        raise Refusal("{}: картинка больше {} МБ".format(where, limit // MB))
    if "instagram" in plats:
        _check_instagram(caption, w, h, where)
    return Post(id=pid, time=when, platforms=plats, file=fname, caption=caption,
                sha256=sha, caption_sha256=csha, image=image, width=w, height=h)


def _check_instagram(caption, w, h, where):
    if not (320 <= w <= 1440):
        raise Refusal("{}: instagram — ширина 320..1440".format(where))
    if not (w * 5 >= h * 4 and w * 100 <= h * 191):
        raise Refusal("{}: instagram — пропорция от 4:5 до 1.91:1".format(where))
    if len(caption) > IG_MAX_CAPTION:
        raise Refusal("{}: instagram — подпись больше 2200 символов".format(where))
    if caption.count("#") > IG_MAX_TAGS:
        raise Refusal("{}: instagram — больше 30 хэштегов".format(where))
    if caption.count("@") > IG_MAX_MENTIONS:
        raise Refusal("{}: instagram — больше 20 упоминаний".format(where))


def approval_state(cfg, plan):
    """('none', None) | ('ok', info) | ('mismatch', sha_в_файле). Битый approve.json — Refusal."""
    path = os.path.join(cfg.plan_dir, "approve.json")
    if not os.path.lexists(path):
        return "none", None
    raw = read_regular(path, "approve.json")
    obj = parse_json_strict(raw, "approve.json")
    check_keys(obj, APPROVE_KEYS, "approve.json")
    for key in APPROVE_KEYS:
        if not isinstance(obj[key], str):
            raise Refusal("approve.json: {} должен быть строкой".format(key))
    if obj["plan_sha256"] != plan.sha256:
        return "mismatch", obj["plan_sha256"]
    return "ok", {"approved_at": obj["approved_at"], "approved_by": obj["approved_by"]}


def gap_warnings(plan):
    out = []
    for a, b in zip(plan.posts, plan.posts[1:]):
        if b.time - a.time < GAP:
            out.append((a.id, b.id))
    return out
