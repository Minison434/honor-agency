"""Просьбы из чатов: разбор chat.md, очистка от личных данных, поиск просьб, markdown."""

import json
import os
import re
from datetime import datetime, timezone

from honor_bridge.common import KYIV

LINE_RE = re.compile(r"^\*\*(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\*\* — (.+?): ?(.*)$")
REPLY_RE = re.compile(r"\(ответ на #\d+\)")
REPLY_TAIL_RE = re.compile(r"\(ответ на #(\d+)\)\s*$")
JSONL_NAME = "messages.jsonl"
MEDIA_RE = re.compile(r"\[media:([^\]]*)\]")
SKIPPED_RE = re.compile(r"\[пропущено >50МБ\]")
VOICE_EXT = (".oga", ".ogg")
VOICE_PREFIX = "(голосовое) "

# --- sanitize ---

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
URL_RE = re.compile(r"(?:https?://|www\.)\S+")
DATE_RES = (
    re.compile(r"\b\d{2}\.\d{2}\.\d{4}\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
)
PHONE_RE = re.compile(r"\+[\d\s\-().]*\d|(?<![\w+])\(?\d[\d\s\-()]*\d")
SECRET_KEY_RE = re.compile(
    r"\b(password|passwd|pass|pwd|пароль|пароля|паролі|пасс|логин|логін|login|token|токен)\b",
    re.IGNORECASE,
)
SECRET_SEP_RE = re.compile(r"[ \t]*[:=\-—]")
ASCII_TOKEN_RE = re.compile(r"[\x21-\x7e]{3,}")
TOKEN_PUNCT = ".,;:()\"'«»?[]{}"
PH_MARK = "\ue000"
PH_END = "\ue001"
PH_URL = "\ue002"
REDACTED = "[вырезано]"
# Слова в нижнем регистре, которые sanitize не вырезает; заполняются из config.json (keep_words) в main.
KEEP_WORDS = set()
# После ключа: ASCII-токены (>=3) вырезаются; метки [..] и маркеры дат/URL не трогаем.
TAIL_PUNCT = ".,;:!?)\"'»}"
AFTER_KEY_RE = re.compile(
    rf"(\[[^\]\n]*\]|{PH_MARK}\d+{PH_END}|{PH_URL}\d+{PH_END})|([\x21-\x7e]+)"
)


def _protect(text, pattern, store, marker, repl=None):
    def _sub(m):
        store.append(m.group(0) if repl is None else repl(m.group(0)))
        return f"{marker}{len(store) - 1}{PH_END}"

    return pattern.sub(_sub, text)


def _cut_url(url):
    return re.sub(r"[?#].*$", "", url)


def _phone_sub(m):
    s = m.group(0)
    digits = sum(ch.isdigit() for ch in s)
    return "[номер]" if digits >= 9 else s


def _secret_sub(text):
    out = []
    pos = 0
    for m in SECRET_KEY_RE.finditer(text):
        if m.start() < pos:
            continue
        out.append(text[pos:m.end()])
        pos = m.end()
        sep = SECRET_SEP_RE.match(text, pos)
        if sep:
            eol = text.find("\n", sep.end())
            eol = len(text) if eol == -1 else eol
            out.append(sep.group(0) + " ")
            out.append(REDACTED)
            pos = eol
            continue
        tok = re.compile(r"[ \t]+(\S+)").match(text, pos)
        if tok and ASCII_TOKEN_RE.fullmatch(tok.group(1)):
            out.append(tok.group(0)[: len(tok.group(0)) - len(tok.group(1))])
            out.append(REDACTED)
            pos = tok.end()
    out.append(text[pos:])
    return "".join(out)


def _after_key_sub(text):
    """Если в тексте есть слово-ключ, все ASCII-токены (>=3) после него вырезаются."""
    m = SECRET_KEY_RE.search(text)
    if not m:
        return text

    def _sub(t):
        if t.group(1) is not None:
            return t.group(1)
        s = t.group(2)
        core = s.rstrip(TAIL_PUNCT)
        if len(core) < 3:
            return s
        return REDACTED + s[len(core):]

    return text[: m.end()] + AFTER_KEY_RE.sub(_sub, text[m.end():])


def _token_sub(m):
    tok = m.group(0)
    lead = len(tok) - len(tok.lstrip(TOKEN_PUNCT))
    core = tok[lead:].rstrip(TOKEN_PUNCT)
    if not core or PH_MARK in core or PH_URL in core or core.lower() in KEEP_WORDS:
        return tok
    has_lat_lo = re.search(r"[a-z]", core) is not None
    has_lat_up = re.search(r"[A-Z]", core) is not None
    has_lat = has_lat_lo or has_lat_up
    has_digit = re.search(r"\d", core) is not None
    has_special = re.search(r"[!@#$%^&*]", core) is not None
    alnum = re.fullmatch(r"[A-Za-z0-9]+", core) is not None
    cut = (
        (len(core) >= 8 and has_lat_lo and has_lat_up and has_digit and alnum)
        or (len(core) >= 6 and has_lat and has_digit and has_special and re.fullmatch(r"[\x21-\x7e]+", core))
        or (len(core) >= 20 and alnum)
    )
    if not cut:
        return tok
    return tok[:lead] + REDACTED + tok[lead + len(core):]


def sanitize(text):
    """Убирает почты, URL-хвосты, телефоны, пароли и похожие на секреты токены."""
    text = str(text)
    dates = []
    for pat in DATE_RES:
        text = _protect(text, pat, dates, PH_MARK)
    text = EMAIL_RE.sub("[почта]", text)
    urls = []
    text = _protect(text, URL_RE, urls, PH_URL, repl=_cut_url)
    text = PHONE_RE.sub(_phone_sub, text)
    text = _secret_sub(text)
    text = _after_key_sub(text)
    text = re.sub(r"\S+", _token_sub, text)
    text = re.sub(
        rf"{PH_MARK}(\d+){PH_END}",
        lambda m: dates[int(m.group(1))],
        text,
    )
    text = re.sub(
        rf"{PH_URL}(\d+){PH_END}",
        lambda m: urls[int(m.group(1))],
        text,
    )
    return text


# --- parse_chat ---

ASR_LABEL_RE = re.compile(r"^\[[a-z]{2,3} \d+s\]\s*")


def _voice_id(medias):
    """id голосового (имя файла без расширения до первого '_') или None, если голосового нет."""
    for med in medias:
        for tok in re.split(r"[\s,]+", med):
            if tok.lower().endswith(VOICE_EXT):
                stem = os.path.splitext(os.path.basename(tok))[0]
                return stem.split("_", 1)[0]
    return None


def _read_asr(asr_dir, chat_name, vid):
    """Расшифровка asr_dir/<chat_name>/<vid>.txt или '' (нет файла / пусто)."""
    path = os.path.join(asr_dir, chat_name, f"{vid}.txt")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
    except (FileNotFoundError, NotADirectoryError):
        return ""
    raw = ASR_LABEL_RE.sub("", raw.strip(), count=1)
    return re.sub(r"[\r\n]+", " ", raw).strip()


def _read_ids(path, dts):
    """id из messages.jsonl рядом с chat.md, по одному на сообщение, или все None.

    Не совпало число непустых строк или минута UTC хоть одной пары, битый JSON — все None.
    Нет файла — молча все None. Прочие OSError поднимаются.
    """
    none = [None] * len(dts)
    jpath = os.path.join(os.path.dirname(os.path.abspath(path)), JSONL_NAME)
    try:
        with open(jpath, encoding="utf-8", errors="replace") as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    except FileNotFoundError:
        return none
    if len(lines) != len(dts):
        return none
    ids = []
    try:
        for ln, dt in zip(lines, dts):
            obj = json.loads(ln)
            if not isinstance(obj, dict):
                return none
            jid = obj.get("id")
            if type(jid) is not int:
                return none
            date = obj.get("date")
            if not isinstance(date, str):
                return none
            jd = datetime.fromisoformat(date)
            if jd.tzinfo is None:
                jd = jd.replace(tzinfo=timezone.utc)
            jd = jd.astimezone(timezone.utc)
            if jd.replace(second=0, microsecond=0) != dt:
                return none
            ids.append(jid)
    except (ValueError, TypeError):
        return none
    return ids


def parse_chat(path, asr_dir=None, chat_name=None):
    """chat.md -> список сообщений. Строки, не подходящие под шаблон, пропускаются.

    Каждому сообщению: idx (0, 1, 2... — порядок среди распознанных строк),
    reply_to (int из «(ответ на #N)» в самом конце строки или None),
    id (из messages.jsonl рядом, см. _read_ids, или None).

    asr_dir: если задан, расшифровки голосовых берутся из asr_dir/<chat_name>/<id>.txt;
    chat_name по умолчанию — имя папки, где лежит chat.md.
    """
    if asr_dir and chat_name is None:
        chat_name = os.path.basename(os.path.dirname(os.path.abspath(path)))
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.rstrip("\r\n")
            m = LINE_RE.match(line)
            if not m:
                continue
            stamp, author, rest = m.groups()
            dt = datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
            medias = MEDIA_RE.findall(rest)
            vid = _voice_id(medias)
            voice = vid is not None
            tail = REPLY_TAIL_RE.search(rest)
            reply_to = int(tail.group(1)) if tail else None
            text = MEDIA_RE.sub(" ", rest)
            text = REPLY_RE.sub(" ", text)
            text = SKIPPED_RE.sub(" ", text)
            text = re.sub(r"\s+", " ", text).strip()
            transcribed = False
            if voice and asr_dir and vid:
                tr = _read_asr(asr_dir, chat_name, vid)
                if tr:
                    transcribed = True
                    text = f"{text} {tr}".strip()
            out.append({
                "dt": dt,
                "author": author.strip(),
                "text": text,
                "voice": voice,
                "transcribed": transcribed,
                "idx": len(out),
                "reply_to": reply_to,
            })
    ids = _read_ids(path, [m["dt"] for m in out])
    for m, jid in zip(out, ids):
        m["id"] = jid
    return out


# --- is_request ---

REQ_PREFIXES = (
    "дайте", "скинь", "скиньте", "пришли", "пришлите", "надішл", "відправ", "отправ",
    "надайте", "треба", "потрібн", "нужно", "нужен", "нужна", "нужны", "надо", "звіт",
    "отчет", "отчёт", "report", "дедлайн", "deadline", "нагадую", "напоминаю", "чекаю",
    "чекаємо", "ждем", "ждём", "коли", "когда", "можете", "можеш", "можешь", "можна",
    "можно", "прошу", "будь ласка", "пожалуйста", "please", "waiting", "зроб", "сдела",
    "додай", "додати", "добав", "замін", "замен", "змін", "измен", "прибер", "приберіть",
    "убер", "виправ", "исправ", "запуст", "зупин", "останов", "вимкн", "выключ",
    "перевір", "провер", "оплат", "важлив", "важно", "срочно", "термінов", "asap",
)
REQ_WORDS = ("дай", "жду", "need", "send", "pls")
REQ_PHRASES = ("can you", "could you")
REQ_RE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(p) + r"\w*" for p in REQ_PREFIXES)
    + r")"
    + r"|(?<!\w)(?:"
    + "|".join(REQ_WORDS + REQ_PHRASES)
    + r")(?!\w)"
    + r"|(?<!\w)до\s+(?:понеділка|вівторка|середи|четверга|п['’]ятниці|суботи|неділі"
    + r"|понедельника|вторника|среды|пятницы|субботы|воскресенья|конца|кінця|завтра)(?!\w)"
    + r"|(?<!\w)до\s+\d{1,2}(?!\d)"
    + r"|(?<!\d)20-[хx]"
    + r"|\?",
    re.IGNORECASE,
)


def is_request(text):
    return REQ_RE.search(str(text)) is not None


# --- has_ask ---

def _exact(words):
    alts = "|".join(r"\s+".join(re.escape(p) for p in w.split()) for w in words)
    return re.compile(r"(?<!\w)(?:" + alts + r")(?!\w)", re.IGNORECASE)


def _wild(prefixes):
    alts = "|".join(re.escape(p) + r"\w*" for p in prefixes)
    return re.compile(r"(?<!\w)(?:" + alts + r")", re.IGNORECASE)


ASK_B = _exact((
    "будь ласка", "будьласка", "пожалуйста", "прошу", "плз", "пж",
    "please", "pls", "can you", "could you", "need", "send", "check",
))
ASK_C = _exact((
    "треба", "нужно", "нужен", "нужна", "нужны", "надо", "дедлайн", "deadline", "asap",
    "срочно", "важливо", "важно", "нагадую", "напоминаю",
))
ASK_C_WILD = _wild(("потрібн", "термінов"))
ASK_D = _exact((
    "дай", "дайте", "скинь", "скиньте", "пришли", "пришлите", "надішли", "надішліть",
    "відправ", "відправте", "отправь", "отправьте", "надайте", "зроби", "зробіть",
    "сделай", "сделайте", "додай", "додайте", "добавь", "добавьте", "зміни", "змініть",
    "замени", "замените", "поміняйте", "прибери", "приберіть", "убери", "уберите",
    "виправ", "виправте", "исправь", "исправьте", "запусти", "запустіть", "запустите",
    "зупини", "зупиніть", "останови", "остановите", "вимкни", "вимкніть", "выключи",
    "выключите", "перевір", "перевірте", "проверь", "проверьте", "оплати", "оплатіть",
    "оплатите", "опублікуй", "опублікуйте", "опубликуй", "опубликуйте", "напиши",
    "напишіть", "напишите", "подивись", "подивіться", "посмотри", "посмотрите",
    "скажи", "скажіть", "скажите", "покажи", "покажіть", "покажите", "узгодь",
    "узгодьте", "согласуй", "согласуйте", "уточни", "уточніть", "уточните",
))
ASK_E = _exact((
    "можеш", "можете", "можешь", "сможешь", "зможеш", "зможете", "скажешь", "скажеш",
    "скинешь", "скинеш", "сделаете", "зробите",
))
ASK_F = _wild(("звіт", "отчет", "отчёт", "report"))
ASK_G_A = _exact(("жду", "чекаю", "чекаємо", "ждем", "ждём"))
ASK_G_B = re.compile(
    r"(?<!\w)(?:від\s+вас|от\s+вас|твій|твой|ваш\w*)", re.IGNORECASE)
ASK_H = _exact((
    "добавить", "сделать", "убрать", "поменять", "изменить", "запустить", "отправить",
    "скинуть", "проверить", "исправить", "додати", "зробити", "прибрати", "змінити",
    "запустити", "відправити", "перевірити", "виправити", "опублікувати",
))
ASK_H_BLOCK = _exact((
    "я", "хотел", "хотела", "хотів", "хотіла", "буду", "будем", "будемо", "планую", "планирую",
))
ASK_I = re.compile(r"(?:^|[.!\n])\s*(?:@\w+\s*)?(?:коли|когда)(?!\w)", re.IGNORECASE)
ASK_J = re.compile(
    r"(?<!\w)(?:давайте(?!\w)|до\s+\d"
    r"|до\s+(?:понеділка|вівторка|середи|четверга|п['’]ятниці|понедельника|вторника"
    r"|среды|пятницы|конца|кінця|завтра)(?!\w))",
    re.IGNORECASE,
)
ASK_J_BLOCK = _wild(("чека", "почека", "подожд", "встигн"))
ASK_J_BLOCK_EXACT = _exact(("скажу",))


def has_ask(text):
    """Признак просьбы/ожидания ответа по тексту. Без учёта регистра; при сомнении — True."""
    t = str(text)
    if "?" in URL_RE.sub(" ", t):
        return True
    if ASK_B.search(t) or ASK_C.search(t) or ASK_C_WILD.search(t):
        return True
    if ASK_D.search(t) or ASK_E.search(t) or ASK_F.search(t):
        return True
    if ASK_G_A.search(t) and ASK_G_B.search(t):
        return True
    if ASK_H.search(t) and not ASK_H_BLOCK.search(t):
        return True
    if ASK_I.search(t):
        return True
    if ASK_J.search(t) and not (ASK_J_BLOCK.search(t) or ASK_J_BLOCK_EXACT.search(t)):
        return True
    return False


# --- find_requests / render ---

def _norm(name):
    return str(name).strip().casefold()


def is_unclear(text, keywords, voice_only=False):
    """Запись из общего чата без слов-ключей клиента. Голосовое без текста — всегда да.

    Слово ищется как подстрока, без учёта регистра. Пустые ключи пропускаются.
    """
    if voice_only:
        return True
    low = str(text).casefold()
    words = [str(k).strip().casefold() for k in keywords or []]
    return not any(w and w in low for w in words)


def _idx(m, pos):
    return m.get("idx", pos)


def _status_of(req, ours, now):
    """Статус просьбы req=(dt, idx, id) по нашим сообщениям ours=[(dt, idx, reply_to)] того же чата.

    answered: есть наше с reply_to == id; after: есть наше позже (dt, idx); иначе waiting.
    Возвращает (status, status_at, wait_hours).
    """
    rdt, ridx, rid = req
    if rid is not None:
        hits = [o[0] for o in ours if o[2] is not None and o[2] == rid]
        if hits:
            return "answered", min(hits), None
    after = [o[0] for o in ours if (o[0], o[1]) > (rdt, ridx)]
    if after:
        return "after", min(after), None
    hours = max(0, int((now - rdt).total_seconds() // 3600))
    return "waiting", None, hours


def status_text(r):
    """Текст статуса для markdown и сводки; у записи без status — пустая строка."""
    st = r.get("status")
    if st == "answered":
        return f"ответили {r['status_at'].astimezone(KYIV):%d.%m %H:%M}"
    if st == "after":
        return f"наши писали после: {r['status_at'].astimezone(KYIV):%d.%m %H:%M}"
    if st == "waiting":
        return f"ЖДЁТ ОТВЕТА {r['wait_hours']} ч"
    return ""


def _keep(dt, status, since, waiting_since):
    """Просьба берётся: не старше since или ждущая и не старше waiting_since (границы включительно)."""
    if dt >= since:
        return True
    return status == "waiting" and waiting_since is not None and dt >= waiting_since


def _addressed(text, reply_to, our_ids, nicks, words):
    """Сообщение обращено к нам: ответ на наше, «@ник» из nicks или слово о работе из words."""
    if reply_to is not None and reply_to in our_ids:
        return True
    for nick in nicks:
        if re.search(r"@" + re.escape(nick) + r"(?![A-Za-z0-9_])", text, re.IGNORECASE):
            return True
    low = text.casefold()
    return any(w in low for w in words)


def _bucket(mention, text, reply_to, our_ids, status, voice_only, nicks, words):
    """main | aside (чат с упоминаниями, не к нам) | noask (ждёт ответа, но без признаков просьбы)."""
    if mention and not _addressed(text, reply_to, our_ids, nicks, words):
        return "aside"
    if status == "waiting" and not voice_only and not has_ask(text):
        return "noask"
    return "main"


def find_requests(chats, our_authors, ignore_authors, since, shared_names=(), keywords=(), now=None,
                  waiting_since=None, mention_chat_names=(), our_nicks=(), work_words=()):
    """shared_names — имена чатов, которые общие с другими клиентами: там unclear по keywords.

    now — aware UTC, для wait_hours (по умолчанию сейчас). Статус ищется по всему чату.
    waiting_since — начало окна ждущих ответа (None — только since). Берётся не раньше min(since, waiting_since).
    mention_chat_names — чаты, где сообщения без обращения к нам уходят в bucket "aside".
    our_nicks, work_words — признаки обращения к нам (см. _addressed). Каждой записи ставится bucket.
    """
    now = now or datetime.now(timezone.utc)
    our = {_norm(a) for a in our_authors}
    ignore = {_norm(a) for a in ignore_authors}
    shared = set(shared_names)
    mention = set(mention_chat_names)
    nicks = [str(n) for n in our_nicks or [] if str(n).strip()]
    words = [str(w).casefold() for w in work_words or [] if str(w).strip()]
    floor = since if waiting_since is None else min(since, waiting_since)
    found = []
    for chat_name, msgs in chats.items():
        ours = [(m["dt"], _idx(m, pos), m.get("reply_to"))
                for pos, m in enumerate(msgs) if _norm(m["author"]) in our]
        our_ids = {m.get("id") for m in msgs if _norm(m["author"]) in our and m.get("id") is not None}
        in_mention = chat_name in mention
        for pos, m in enumerate(msgs):
            if m["dt"] < floor:
                continue
            if _norm(m["author"]) in our or _norm(m["author"]) in ignore:
                continue
            idx = _idx(m, pos)
            text = m["text"]
            transcribed = bool(m.get("transcribed"))
            if is_request(text):
                body = sanitize(text)[:300]
                status, status_at, wait = _status_of((m["dt"], idx, m.get("id")), ours, now)
                if not _keep(m["dt"], status, since, waiting_since):
                    continue
                found.append({
                    "dt": m["dt"],
                    "chat": chat_name,
                    "author": m["author"],
                    "text": f"{VOICE_PREFIX}{body}" if transcribed else body,
                    "voice": transcribed,
                    "voice_only": False,
                    "unclear": chat_name in shared and is_unclear(text, keywords),
                    "idx": idx,
                    "status": status,
                    "status_at": status_at,
                    "wait_hours": wait,
                    "bucket": _bucket(in_mention, text, m.get("reply_to"), our_ids, status,
                                      False, nicks, words),
                })
            elif m["voice"] and not transcribed and not text.strip():
                status, status_at, wait = _status_of((m["dt"], idx, m.get("id")), ours, now)
                if not _keep(m["dt"], status, since, waiting_since):
                    continue
                found.append({
                    "dt": m["dt"],
                    "chat": chat_name,
                    "author": m["author"],
                    "text": "[голосовое, текста нет]",
                    "voice": True,
                    "voice_only": True,
                    "unclear": chat_name in shared,
                    "idx": idx,
                    "status": status,
                    "status_at": status_at,
                    "wait_hours": wait,
                    "bucket": _bucket(in_mention, text, m.get("reply_to"), our_ids, status,
                                      True, nicks, words),
                })
    found.sort(key=lambda r: r["dt"], reverse=True)
    return found


def _suffix(r):
    st = status_text(r)
    return f" — {st}" if st else ""


def _block(requests, with_status):
    """Строки раздела: тексты, затем голосовые по чатам. Статус — только если with_status."""
    lines = []
    text_reqs = [r for r in requests if not r["voice_only"]]
    voice_reqs = [r for r in requests if r["voice_only"]]
    for r in text_reqs:
        local = r["dt"].astimezone(KYIV)
        tag = " [проект уточнить]" if r.get("unclear") else ""
        suffix = _suffix(r) if with_status else ""
        lines.append(f"- {local:%d.%m %H:%M} · {r['chat']} · {r['author']}: {r['text']}{tag}{suffix}")
    groups = {}
    for r in voice_reqs:
        groups.setdefault(r["chat"], []).append(r)
    for chat, items in groups.items():
        last_rec = max(items, key=lambda it: (it["dt"], it.get("idx", 0)))
        last = last_rec["dt"].astimezone(KYIV)
        tag = " [проект уточнить]" if any(it.get("unclear") for it in items) else ""
        suffix = _suffix(last_rec) if with_status else ""
        lines.append(
            f"- {chat}: голосовых без текста: {len(items)}, "
            f"последнее {last:%d.%m %H:%M}{tag}{suffix}"
        )
    return lines


def render(client, requests, hours, days):
    lines = [f"# Просьбы: {client} (за {hours} ч, ждущие ответа за {days} дн., время Киев)", ""]
    if not requests:
        lines.append("Новых просьб не найдено.")
    main = [r for r in requests if r.get("bucket", "main") == "main"]
    aside = [r for r in requests if r.get("bucket") == "aside"]
    noask = [r for r in requests if r.get("bucket") == "noask"]
    lines += _block(main, True)
    if aside:
        lines += ["", "## Переписка без обращения к нам"] + _block(aside, False)
    if noask:
        lines += ["", "## Не похоже на просьбу (ответа не ждём)"] + _block(noask, False)
    return "\n".join(lines) + "\n"
