"""Поиск секретов: по именам файлов и папок и по содержимому (в том числе внутри архивов).

find_secrets возвращает только названия сработавших образцов (или «не проверяется»).
Само значение секрета никогда не возвращается и не печатается.
"""
import fnmatch
import gzip
import io
import re
import tarfile
import zipfile

SECRET_DIRS = frozenset({
    "secrets", ".ssh", ".claude", ".git", "node_modules", "venv", ".venv",
    "__pycache__", "db", "pgdata",
})
SECRET_DIR_WORDS = ("profile", "session", "cookies", "user-data")
SECRET_NAME_PATTERNS = (
    "*.key", "*.token", "token", "*.pem", "*.p12", "*.pfx", ".env", ".env.*", "*.env",
    "credentials*", "cookies*", "*.session", "id_rsa*", "id_ed25519*", "*secret*",
    "*.keep.json", ".netrc", ".pgpass",
)
UNVERIFIED = "не проверяется"
MAX_UNPACK_BYTES = 200 * 1024 * 1024
# архивы глубже этого уровня не открываем: их содержимое считается непроверенным
MAX_ARCHIVE_DEPTH = 2

_PATTERNS = (
    ("Meta", rb"EAA[A-Za-z0-9]{30,}"),
    ("Telegram", rb"\d{8,10}:[A-Za-z0-9_-]{35}"),
    ("PEM private key", rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("Anthropic sk-ant", rb"sk-ant-[A-Za-z0-9_-]{20,}"),
    ("OpenAI sk-", rb"sk-[A-Za-z0-9]{32,}"),
    ("JWT", rb"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
    ("Paperclip pcp_", rb"pcp_[A-Za-z0-9]{20,}"),
    ("GitHub", rb"gh[pousr]_[A-Za-z0-9]{36}"),
    ("Google AIza", rb"AIza[0-9A-Za-z_-]{35}"),
    ("AWS AKIA", rb"AKIA[0-9A-Z]{16}"),
    ("Slack", rb"xox[bap]-[A-Za-z0-9-]{20,}"),
)
_COMPILED = tuple((label, re.compile(rx)) for label, rx in _PATTERNS)


def is_secret_dir(name):
    low = name.lower()
    return low in SECRET_DIRS or any(w in low for w in SECRET_DIR_WORDS)


def is_secret_name(name):
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, pat) for pat in SECRET_NAME_PATTERNS)


def find_secrets(name, data):
    """Список названий образцов, которые сработали в данных (name — имя файла, нужно для архивов)."""
    found = set()
    _scan(name, bytes(data), 0, [MAX_UNPACK_BYTES], found)
    return sorted(found)


def _scan(name, data, depth, budget, found):
    for label, rx in _COMPILED:
        if rx.search(data):
            found.add(label)
    low = name.lower()
    if low.endswith((".zip", ".docx", ".xlsx")) or data[:4] == b"PK\x03\x04":
        kind = "zip"
    elif low.endswith((".gz", ".tgz")) or data[:2] == b"\x1f\x8b":
        kind = "gz"
    elif low.endswith(".tar") or data[257:262] == b"ustar":
        kind = "tar"
    else:
        return
    if depth > MAX_ARCHIVE_DEPTH:
        found.add(UNVERIFIED)
        return
    try:
        if kind == "zip":
            _scan_zip(data, depth, budget, found)
        elif kind == "gz":
            _scan_gzip(name, data, depth, budget, found)
        else:
            _scan_tar(data, depth, budget, found)
    except Exception:  # не распаковалось или превышен лимит
        found.add(UNVERIFIED)


def _read_limited(fh, budget):
    chunk = fh.read(budget[0] + 1)
    if len(chunk) > budget[0]:
        raise ValueError("превышен лимит распаковки")
    budget[0] -= len(chunk)
    return chunk


def _scan_zip(data, depth, budget, found):
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            with zf.open(info) as fh:
                chunk = _read_limited(fh, budget)
            _scan(info.filename, chunk, depth + 1, budget, found)


def _scan_gzip(name, data, depth, budget, found):
    low = name.lower()
    if low.endswith(".tgz"):
        inner_name = name[:-4] + ".tar"
    elif low.endswith(".gz"):
        inner_name = name[:-3]
    else:
        inner_name = name
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
        inner = _read_limited(gz, budget)
    _scan(inner_name, inner, depth + 1, budget, found)


def _scan_tar(data, depth, budget, found):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
        for m in tf:
            if not m.isfile():
                continue
            fh = tf.extractfile(m)
            chunk = _read_limited(fh, budget)
            _scan(m.name, chunk, depth + 1, budget, found)
