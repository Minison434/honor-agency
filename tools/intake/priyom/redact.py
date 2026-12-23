"""Вырезание карт, IBAN, паролей, токенов.

`sanitize` и всё, что она использует: КОПИЯ из honor-bridge, honor_bridge/prosby.py (раздел
«sanitize»). Шаблоны карт и IBAN: из сборщика tg_collect.py (mask_secrets).
Добавлены только токены ботов и ключи с приставками (BOT_RE, PREFIX_RE).
"""

import re

_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b")
BOT_RE = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}")
PREFIX_RE = re.compile(r"\b(?:sk|ghp|gho|xoxb|xoxp|AIza)[-_A-Za-z0-9]{20,}")

# --- копия honor_bridge/prosby.py ---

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
    if not core or PH_MARK in core or PH_URL in core or core.lower() == "9primers":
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


# --- конец копии ---


def redact(text):
    text = str(text).replace(PH_MARK, "").replace(PH_END, "").replace(PH_URL, "")
    for pattern in (BOT_RE, PREFIX_RE, _IBAN, _CARD):
        text = pattern.sub(REDACTED, text)
    return sanitize(text)
