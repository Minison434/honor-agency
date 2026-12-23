"""Очистка недоверенного текста из файлов клиентов."""

import re
import unicodedata

LINE_LIMIT = 300
_MARK_RE = re.compile(r"sobytie\s*:", re.IGNORECASE)


def clean(s):
    """Убрать управляющие и невидимые символы, обезвредить метку `sobytie:`."""
    s = str(s).replace("\t", " ")
    s = "".join(ch for ch in s if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Zl", "Zp"))
    return _MARK_RE.sub("sobytie_", s).replace("@", "(at)")  # не будить по упоминаниям


def short(s, limit=LINE_LIMIT):
    return s if len(s) <= limit else s[: limit - 1] + "…"


def norm(s):
    return " ".join(str(s).split()).casefold()
