"""Общие функции: часовой пояс, запись файлов, формат даты."""

import os
import re
import tempfile
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")

_ISO_DAY = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def _make_dirs(folder):
    """Создаёт недостающие папки; каждой созданной ставит 0o755, существующие не трогает."""
    missing = []
    p = os.path.abspath(folder)
    while not os.path.isdir(p):
        missing.append(p)
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    for d in reversed(missing):
        try:
            os.mkdir(d)
        except FileExistsError:
            continue
        os.chmod(d, 0o755)


def write_text(path, text):
    """Атомарная запись utf-8 с правами 0o644. Процесс может работать с umask 0077."""
    folder = os.path.dirname(os.path.abspath(path))
    _make_dirs(folder)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def fmt_day(s):
    """'2026-12-21' -> '21.12.2026'. Не разобрано — вернуть как есть."""
    m = _ISO_DAY.match(str(s)) if s is not None else None
    if not m:
        return s
    y, mo, d = m.groups()
    return f"{d}.{mo}.{y}"
