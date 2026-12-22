"""Имена объектов: запрещённые символы, нормализация, похожесть на защищённое имя.

Всё, что сомнительно, считается похожим: ложный отказ безопасен, пропущенная защита нет.
"""

import re
import unicodedata

BAD_CATEGORIES = ("Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn")
COMBINING = "M"
_MARK_TAIL = re.compile(r" \[mx [^\]]*\]$")

# Default_Ignorable и пустые знаки: удаляются до и после NFKC (NFKC меняет U+3164/U+FFA0 на U+1160)
_IGNORABLE_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160),
    (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E),
    (0x2060, 0x206F), (0x2800, 0x2800), (0x3164, 0x3164), (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)

# визуально похожие на латиницу буквы (после casefold)
_HOMOGLYPHS = {
    # кириллица
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    "і": "i", "ѕ": "s", "ј": "j", "ԁ": "d", "ӏ": "l", "к": "k", "м": "m",
    "н": "h", "т": "t", "в": "b", "ү": "y", "һ": "h", "ԛ": "q", "ԝ": "w",
    "ѵ": "v",
    # греческая
    "α": "a", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p",
    "τ": "t", "υ": "u", "χ": "x",
}

# цифры и l, которые в имени читаются как буквы (после гомоглифов)
_DIGIT_LETTERS = {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "l": "i"}


def _is_ignorable(ch):
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _IGNORABLE_RANGES)


def bad_chars(s):
    """True, если есть управляющие/невидимые/разделители/приватные/неназначенные символы,
    пустые знаки (Default_Ignorable), либо пробельный символ, кроме обычного пробела U+0020."""
    for ch in s:
        if _is_ignorable(ch):
            return True
        cat = unicodedata.category(ch)
        if cat in BAD_CATEGORIES:
            return True
        if cat == "Zs" and ch != " ":
            return True
    return False


def _strip_ignorable(s):
    return "".join(ch for ch in s if not _is_ignorable(ch))


def norm(s):
    """Без пустых знаков, NFKC, без Cf, все разделители в один пробел, strip, casefold."""
    s = _strip_ignorable(s)
    s = unicodedata.normalize("NFKC", s)
    s = _strip_ignorable(s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    s = " ".join(part for part in s.split())
    return s.casefold()


def base_name(s):
    """norm без хвоста метки создания « [mx ...]» (метка — наша, при сравнении имён не учитывается)."""
    return _MARK_TAIL.sub("", norm(s))


def _skeleton_words(s):
    """Слова скелета: norm, NFKD без диакритики, гомоглифы, цифры/l как буквы.
    Разделитель слов — всё, что не буква и не цифра."""
    t = unicodedata.normalize("NFKD", norm(s))
    t = "".join(ch for ch in t if not unicodedata.category(ch).startswith(COMBINING))
    t = t.casefold()
    t = "".join(_HOMOGLYPHS.get(ch, ch) for ch in t)
    t = "".join(_DIGIT_LETTERS.get(ch, ch) for ch in t)
    words, cur = [], []
    for ch in t:
        if ch.isalnum():
            cur.append(ch)
        elif cur:
            words.append("".join(cur))
            cur = []
    if cur:
        words.append("".join(cur))
    return words


def _word_eq(cand, want):
    """Слово равно want или want + только цифры в конце."""
    if cand == want:
        return True
    return cand.startswith(want) and cand[len(want):].isdigit()


def similar(protected, candidate):
    """True, если candidate может быть тем же объектом, что protected (для новых имён).

    (а) слова protected идут в candidate подряд и по порядку;
    (б) одно слово candidate равно слитным словам protected.
    Пустой скелет protected — отказ (fail-closed)."""
    pw = _skeleton_words(protected)
    if not pw:
        return True
    cw = _skeleton_words(candidate)
    k = len(pw)
    for i in range(len(cw) - k + 1):
        if all(_word_eq(cw[i + t], pw[t]) for t in range(k)):
            return True
    joined = "".join(pw)
    return any(_word_eq(w, joined) for w in cw)
