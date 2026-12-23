#!/usr/bin/env python3
"""Копия Paperclip: хранилище по sha256 + manifest-снимок на каждый запуск.

Раскладка папки копий (dest):
  objects/<2 символа>/<sha256>                 содержимое файлов и дамп базы (0600, папки 0700)
  snapshots/paperclip-ГГГГММДД-ЧЧММСС.json.gz  manifest копии: что где лежит и sha256 каждого объекта
  snapshots/<снимок>.sha256                    пишется ПОСЛЕДНИМ, после os.sync()
  snapshots/<снимок>.ok                        маркер успешной проверки (verify)
Старые paperclip-*.tar.gz в dest не читаются и не удаляются (run пишет предупреждение).

Команды:
  backup.py --config FILE run
  backup.py --config FILE verify
  backup.py --config FILE restore --to PATH [--archive SNAPSHOT]
  backup.py --config FILE rotate
  backup.py --config FILE status
  backup.py status --file PATH [PATH ...]     (без --config; файлы status_file разных копий)

Коды выхода: 0 — ок, 1 — ошибка (понятное сообщение по-русски в stderr; status пишет в stdout одну строку).
"""
import argparse
import datetime as dt
import fcntl
import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from secretscan import find_secrets, is_secret_dir, is_secret_name  # noqa: E402

MB = 1024 * 1024
GB = 1024 * MB
LOCK_NAME = ".backup.lock"
SHA_SUFFIX = ".sha256"
OK_SUFFIX = ".ok"
BAD_SUFFIX = ".bad"
ENC_SUFFIX = ".enc"
OBJ_DIR = "objects"
SNAP_DIR = "snapshots"
SNAP_SUFFIX = ".json.gz"
SNAP_RE = re.compile(r"^paperclip-(\d{8}-\d{6})\.json\.gz$")
ARCHIVE_RE = re.compile(r"^paperclip-(\d{8}-\d{6})\.tar\.gz$")  # старый формат: только считаем
ENC_RE = re.compile(r"^paperclip-(\d{8}-\d{6})\.tar\.gz\.enc$")
DUMP_RE = re.compile(r"^paperclip-\d{8}-\d{6}\.sql\.gz$")
TIME_FMT = "%Y%m%d-%H%M%S"
SQLITE_MAGIC = b"SQLite format 3\x00"
SKIP_SUFFIXES = ("-wal", "-shm", "-journal")
SKIP_DIRS = frozenset({"node_modules", "venv", ".venv", "__pycache__"})
MANIFEST = "manifest.json"
HEX64_RE = re.compile(r"[0-9a-f]{64}")
DUMP_DELIM = "-- paperclip statement breakpoint 69f6f3f1-42fd-46a6-bf17-d1d85f8f3900"
DUMP_TABLE_RE = re.compile(r"^-- Table: \S+$")
DUMP_ISSUES_RE = re.compile(r"^-- Data for: public\.issues \((\d+) rows\)$")
SECRET_READ_LIMIT = 20 * MB
ENC_HEAD = 4 * MB
PG_FORBIDDEN_PORT = 54329
PG_TIMEOUT = 120
DAYS_KEEP = 7
WEEKS_KEEP = 4
MONTHS_KEEP = 3
STALE_HOURS = 36
DEFAULT_MIN_FREE_GB = 20
OLD_KEYS = ("dump_cmd", "count_cmd", "env", "second_dir")
OLD_TOP_KEYS = ("min_free_mb",)
STATUS_KEYS = ("copy", "last_success", "last_attempt", "code", "reason",
               "last_verified_copy", "last_verified", "verify_code")
STATUS_MAX = 64 * 1024
CAT_SOURCES, CAT_SPACE, CAT_DB, CAT_LOCK, CAT_SECOND, CAT_AFTER = (
    "sources", "space", "db", "lock", "second", "after")
REASON_OK = "копия сделана"
REASON_OTHER = "копия не сделана, подробности в журнале"
REASON_INTERRUPT = "прервано"
REASON_BY_CAT = {
    CAT_SOURCES: "есть нечитаемые или отсутствующие источники",
    CAT_SPACE: "мало места",
    CAT_DB: "нет свежего целого дампа базы",
    CAT_LOCK: "уже идёт другой запуск",
    CAT_SECOND: "копия сделана, во вторую папку не отправлена",
    CAT_AFTER: "копия сделана, ошибка после записи, подробности в журнале",
}
STATUS_REASONS = (REASON_OK, REASON_OTHER, REASON_INTERRUPT) + tuple(REASON_BY_CAT.values())


class BackupError(Exception):
    """category — причина отказа для файла статуса (одна из CAT_*); текст в статус не попадает."""

    def __init__(self, msg, category=None):
        super().__init__(msg)
        self.category = category


# ---------------------------------------------------------------- конфиг

def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def parse_config(obj):
    if not isinstance(obj, dict):
        raise BackupError("конфиг должен быть JSON-объектом")
    for k in OLD_KEYS:
        if k in obj or (isinstance(obj.get("db"), dict) and k in obj["db"]):
            raise BackupError(f"ключ «{k}» больше не поддерживается: базу берём готовым дампом Paperclip "
                              "(см. docs/BACKUP.md)")
    for k in OLD_TOP_KEYS:
        if k in obj:
            raise BackupError(f"ключ «{k}» больше не поддерживается: используйте min_free_gb (в ГБ) "
                              "и free_check_paths")
    dest = obj.get("dest")
    if not isinstance(dest, str) or not dest:
        raise BackupError("в конфиге не задан dest (папка копий)")
    sources = obj.get("sources")
    if not isinstance(sources, list) or not sources:
        raise BackupError("в конфиге нет sources")
    norm_sources, names = [], set()
    for s in sources:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not isinstance(s.get("path"), str):
            raise BackupError("у каждого источника должны быть name и path")
        name = s["name"]
        if not name or name in (".", "..") or "/" in name or name in names:
            raise BackupError(f"плохое или повторное имя источника: {name!r}")
        optional = s.get("optional", False)
        if not isinstance(optional, bool):
            raise BackupError(f"optional источника «{name}» должен быть true или false")
        names.add(name)
        norm_sources.append({"name": name, "path": s["path"], "optional": optional})
    exclude = obj.get("exclude", [])
    if not isinstance(exclude, list) or not all(isinstance(x, str) for x in exclude):
        raise BackupError("exclude должен быть списком строк (fnmatch-шаблоны)")
    if "db" not in obj:
        raise BackupError("в конфиге нет ключа db (null = без базы)")
    db = obj["db"]
    if db is not None:
        if not isinstance(db, dict) or not isinstance(db.get("backups_dir"), str) or not db["backups_dir"]:
            raise BackupError("db: нужен backups_dir (папка дампов Paperclip) или db = null")
        max_age = db.get("max_age_hours", 3)
        settle = db.get("settle_seconds", 5)
        if not _is_num(max_age) or max_age <= 0:
            raise BackupError("db.max_age_hours должен быть числом > 0")
        if isinstance(settle, bool) or not isinstance(settle, int) or settle < 0:
            raise BackupError("db.settle_seconds должен быть целым >= 0")
        db = {"backups_dir": db["backups_dir"], "max_age_hours": max_age, "settle_seconds": settle}
    status_file = obj.get("status_file")
    if status_file is not None and (not isinstance(status_file, str) or not status_file
                                    or not os.path.isabs(status_file)):
        raise BackupError("status_file: абсолютный путь (строка) или null")
    pg_bin = obj.get("pg_bin")
    if pg_bin is not None and not isinstance(pg_bin, str):
        raise BackupError("pg_bin должен быть строкой или null")
    min_free = obj.get("min_free_gb", DEFAULT_MIN_FREE_GB)
    if not _is_num(min_free) or min_free < 0:
        raise BackupError("min_free_gb должен быть числом >= 0 (ГБ)")
    fcp = obj.get("free_check_paths", ["/", "/mnt/c"])
    if not isinstance(fcp, list) or not all(isinstance(x, str) and x for x in fcp):
        raise BackupError("free_check_paths — список непустых путей (проверка свободного места)")
    second = obj.get("second")
    if second is not None:
        if not isinstance(second, dict) or not isinstance(second.get("dir"), str) or not second["dir"]:
            raise BackupError("second: нужен dir (путь) или null")
        enc = second.get("encrypt_cmd")
        if enc is not None and (not isinstance(enc, list) or not enc or not all(isinstance(a, str) for a in enc)):
            raise BackupError("second.encrypt_cmd: список строк или null")
        second = {"dir": second["dir"], "encrypt_cmd": enc}
    return {
        "dest": dest,
        "sources": norm_sources,
        "exclude": exclude,
        "db": db,
        "pg_bin": pg_bin,
        "min_free_gb": min_free,
        "free_check_paths": list(fcp),
        "second": second,
        "status_file": status_file,
    }


def load_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except OSError as e:
        raise BackupError(f"не могу открыть конфиг {path}: {e}")
    except ValueError as e:
        raise BackupError(f"конфиг {path} — не JSON: {e}")
    return parse_config(obj)


# ---------------------------------------------------------------- мелочи

def _real(p):
    return os.path.realpath(os.path.expanduser(p))


def _within(path, base):
    """path равен base или лежит внутри base."""
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def _ensure_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def _fsync_path(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_sha(path):
    try:
        with open(path, encoding="utf-8") as f:
            tok = f.read().split()
    except (OSError, UnicodeDecodeError):
        return None
    if not tok or not HEX64_RE.fullmatch(tok[0]):
        return None
    return tok[0]


def _atomic_write(path, data):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.remove(tmp)
        raise
    _fsync_path(d)


def _write_sha(archive):
    digest = _sha256(archive)
    _atomic_write(archive + SHA_SUFFIX, f"{digest}  {os.path.basename(archive)}\n".encode())


def _is_good(archive):
    """Файл годен только если есть .sha256 и он совпадает с файлом."""
    if not os.path.isfile(archive) or os.path.islink(archive):
        return False
    expected = _read_sha(archive + SHA_SUFFIX)
    return expected is not None and expected == _sha256(archive)


def _load_snapshot(path):
    """Читает manifest снимка. Ошибка формата или чтения = BackupError."""
    name = os.path.basename(path)
    try:
        with gzip.open(path, "rb") as f:
            m = json.loads(f.read().decode("utf-8"))
    except (OSError, EOFError, ValueError, zlib.error) as e:
        raise BackupError(f"копия {name} не читается: {e}")
    if not isinstance(m, dict) or not isinstance(m.get("files"), list) or "db" not in m:
        raise BackupError(f"копия {name}: manifest не в формате")
    return m


def _snapshot_good(path):
    """Снимок годен: sha256 совпадает и manifest читается."""
    if not _is_good(path):
        return False
    try:
        _load_snapshot(path)
    except BackupError:
        return False
    return True


def _refs(m):
    """Все объекты, на которые ссылается manifest: (метка, sha256, размер)."""
    out = [(e["archive"], e["sha256"], e["size"]) for e in m["files"]]
    if m["db"] is not None:
        out.append((m["db"]["path"], m["db"]["sha256"], m["db"]["size"]))
    return out


def _safe_arc(arc):
    parts = arc.split("/")
    if arc.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise BackupError(f"плохой путь в manifest: {arc!r}")


def _list_archives(d, pattern=ARCHIVE_RE):
    """Все копии по имени (по возрастанию: имя = время)."""
    if not os.path.isdir(d):
        return []
    names = sorted(n for n in os.listdir(d) if pattern.match(n))
    return [os.path.join(d, n) for n in names]


def _archive_time(path):
    m = re.search(r"paperclip-(\d{8}-\d{6})", os.path.basename(path))
    return dt.datetime.strptime(m.group(1), TIME_FMT)


def _remove_copy(path):
    for p in (path, path + SHA_SUFFIX, path + OK_SUFFIX):
        if os.path.lexists(p):
            os.remove(p)


def _obj_path(dest, sha):
    return os.path.join(dest, OBJ_DIR, sha[:2], sha)


def _snap_dir(dest):
    return os.path.join(dest, SNAP_DIR)


def _gb(x):
    return f"{x / GB:.2f}"


class _Lock:
    def __init__(self, dest):
        self.path = os.path.join(dest, LOCK_NAME)
        self.fd = None

    def __enter__(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise BackupError("уже идёт другой запуск копии (lock занят), второй отказан",
                              category=CAT_LOCK)
        self.fd = fd
        return self

    def __exit__(self, *exc):
        os.close(self.fd)
        return False


def _check_placement(cfg):
    targets = [("папка копий", cfg["dest"])]
    if cfg["second"]:
        targets.append(("вторая папка копий", cfg["second"]["dir"]))
        if _real(cfg["second"]["dir"]) == _real(cfg["dest"]):
            raise BackupError("вторая папка копий совпадает с основной")
    for label, path in targets:
        r = _real(path)
        for s in cfg["sources"]:
            if _within(r, _real(s["path"])):
                raise BackupError(f"{label} {path} лежит внутри источника «{s['name']}»")


# ---------------------------------------------------------------- источники и предпроверка

def _excluded(rel, patterns):
    return any(fnmatch.fnmatchcase(rel, p) for p in patterns)


def _secret_by_name(dir_parts, name):
    return is_secret_name(name) or any(is_secret_dir(p) for p in dir_parts)


def scan_sources(cfg):
    """Возвращает (файлы к копированию, пропущенные с причиной, проблемы).
    Проблема = (источник, путь, причина): нечитаемая папка, нечитаемый файл, нет обязательного источника.
    Секретные файлы и папки НЕ пропускаются: их только помечают в manifest."""
    files, skipped, problems = [], [], []
    excl = cfg["exclude"]

    def skip(src, rel, reason):
        skipped.append({"source": src, "path": rel, "reason": reason})

    for s in cfg["sources"]:
        sname, root = s["name"], s["path"]
        try:
            st = os.lstat(root)
        except FileNotFoundError:
            if s["optional"]:
                skip(sname, ".", "нет (optional)")
            else:
                problems.append((sname, root, "обязательный источник не найден"))
            continue
        except OSError as e:
            problems.append((sname, root, f"не читается: {e.strerror or e}"))
            continue
        if stat.S_ISLNK(st.st_mode):
            problems.append((sname, root, "симлинк, не принимаю"))
            continue
        base_name = os.path.basename(os.path.normpath(root))
        if stat.S_ISREG(st.st_mode):
            files.append({"source": sname, "full": root, "rel": base_name, "size": st.st_size,
                          "by_name": _secret_by_name([], base_name)})
            continue
        if not stat.S_ISDIR(st.st_mode):
            problems.append((sname, root, "не папка и не обычный файл"))
            continue
        if os.path.lexists(os.path.join(root, "PG_VERSION")):
            skip(sname, ".", "живая база Postgres (есть PG_VERSION), файлы не копирую")
            continue

        def on_err(e, sname=sname):
            problems.append((sname, e.filename, f"папка не читается: {e.strerror or e}"))

        for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=on_err):
            reldir = os.path.relpath(dirpath, root)
            reldir = "" if reldir == "." else reldir.replace(os.sep, "/")
            dir_parts = [base_name] + (reldir.split("/") if reldir else [])
            keep = []
            for d in sorted(dirnames):
                full = os.path.join(dirpath, d)
                rel = f"{reldir}/{d}" if reldir else d
                if os.path.islink(full):
                    skip(sname, rel, "симлинк")
                elif d in SKIP_DIRS:
                    skip(sname, rel, f"пропускаю: {d}")
                elif _excluded(rel, excl):
                    skip(sname, rel, "исключено настройкой")
                elif os.path.lexists(os.path.join(full, "PG_VERSION")):
                    skip(sname, rel, "живая база Postgres (есть PG_VERSION)")
                else:
                    keep.append(d)
            dirnames[:] = keep
            for f in sorted(filenames):
                full = os.path.join(dirpath, f)
                rel = f"{reldir}/{f}" if reldir else f
                if os.path.islink(full):
                    skip(sname, rel, "симлинк")
                    continue
                try:
                    st = os.lstat(full)
                except OSError as e:
                    problems.append((sname, rel, f"не читается: {e.strerror or e}"))
                    continue
                if not stat.S_ISREG(st.st_mode):
                    skip(sname, rel, "не обычный файл")
                elif _excluded(rel, excl):
                    skip(sname, rel, "исключено настройкой")
                elif f.endswith(SKIP_SUFFIXES):
                    skip(sname, rel, "журнал/WAL базы")
                else:
                    files.append({"source": sname, "full": full, "rel": rel, "size": st.st_size,
                                  "by_name": _secret_by_name(dir_parts, f)})
    return files, skipped, problems


def _probe(path):
    """Открыть и закрыть файл без чтения. None = ок, иначе причина."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        return f"не открывается: {e.strerror or e}"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "не обычный файл"
    finally:
        os.close(fd)
    return None


def _problems_error(problems):
    lines = [f"  - [{w}] {p}: {r}" for w, p, r in problems]
    cat = CAT_DB if all(w == "db" for w, _, _ in problems) else CAT_SOURCES
    return BackupError("копия не начата, есть нечитаемые или отсутствующие источники:\n"
                       + "\n".join(lines) + f"\nвсего {len(problems)}", category=cat)


def preflight(cfg):
    """Полная проверка ДО любых записей: все источники, все включаемые файлы (открыть и закрыть),
    папка дампов. Есть проблемы = одна ошибка со всем списком."""
    files, skipped, problems = scan_sources(cfg)
    db = cfg["db"]
    if db is not None:
        d = db["backups_dir"]
        if not os.path.isdir(d):
            problems.append(("db", d, "папка дампов Paperclip не найдена"))
        else:
            try:
                os.listdir(d)
            except OSError as e:
                problems.append(("db", d, f"папка дампов не читается: {e.strerror or e}"))
    for f in files:
        why = _probe(f["full"])
        if why:
            problems.append((f["source"], f["rel"], why))
    if problems:
        raise _problems_error(problems)
    return files, skipped


def _prev_files(dest):
    """Набор (источник, путь, размер) из последней годной копии."""
    for p in reversed(_list_archives(_snap_dir(dest), SNAP_RE)):
        if _snapshot_good(p):
            m = _load_snapshot(p)
            return {(e["source"], e["path"], e["size"]) for e in m["files"]}
    return set()


def _nearest_existing(p):
    p = os.path.abspath(p)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def _check_free(cfg, new_bytes):
    """До начала: каждый путь из free_check_paths свободен >= min_free_gb; на dest — ещё и новые файлы.
    Путь не найден или не проверяется = отказ."""
    need = cfg["min_free_gb"] * GB
    dest = cfg["dest"]
    problems = []
    for p in cfg["free_check_paths"]:
        if not os.path.exists(p):
            problems.append(f"{p}: путь не найден, место не проверить")
            continue
        try:
            free = shutil.disk_usage(p).free
        except OSError as e:
            problems.append(f"{p}: место не проверяется: {e.strerror or e}")
            continue
        if free < need:
            problems.append(f"{p}: свободно {_gb(free)} ГБ, нужно не меньше {_gb(need)} ГБ")
    try:
        free = shutil.disk_usage(_nearest_existing(dest)).free
    except OSError as e:
        problems.append(f"{dest}: место не проверяется: {e.strerror or e}")
    else:
        want = need + new_bytes
        if free < want:
            problems.append(f"{dest}: свободно {_gb(free)} ГБ, нужно {_gb(want)} ГБ "
                            f"(минимум {_gb(need)} ГБ + новые файлы {_gb(new_bytes)} ГБ)")
    if problems:
        raise BackupError("мало места или путь не проверяется:\n  - " + "\n  - ".join(problems),
                          category=CAT_SPACE)


# ---------------------------------------------------------------- дамп Paperclip

def _sig(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _walk_dump(path, on_piece=None):
    """Читает paperclip-*.sql.gz построчно. Куски делятся строкой DUMP_DELIM.
    Целый дамп: gzip читается до конца, файл заканчивается разделителем,
    последний непустой кусок заканчивается COMMIT;. on_piece(text) получает каждый непустой кусок.
    Возвращает {whole, reason, tables, issues}."""
    tables, issues_vals = 0, []
    piece, last_nonblank = [], None
    nonempty, last_ok = 0, False
    with gzip.open(path, "rt", encoding="utf-8", newline="\n") as f:
        for line in f:
            text = line[:-1] if line.endswith("\n") else line
            if text == DUMP_DELIM:
                body = "".join(piece)
                if body.strip():
                    nonempty += 1
                    last_ok = last_nonblank is not None and last_nonblank.endswith("COMMIT;")
                    if on_piece is not None:
                        on_piece(body)
                piece, last_nonblank = [], None
                continue
            piece.append(line)
            if text.strip():
                last_nonblank = text.rstrip()
                if DUMP_TABLE_RE.match(text):
                    tables += 1
                m = DUMP_ISSUES_RE.match(text)
                if m:
                    issues_vals.append(int(m.group(1)))
    reason = None
    if "".join(piece).strip():
        reason = "нет разделителя после последнего куска (дамп обрезан)"
    elif nonempty == 0:
        reason = "дамп пустой"
    elif not last_ok:
        reason = "последний кусок не заканчивается COMMIT;"
    elif len(issues_vals) > 1:
        reason = "блок Data for: public.issues дважды"
    return {"whole": reason is None, "reason": reason, "tables": tables,
            "issues": issues_vals[0] if issues_vals else 0}


def _take_dump(src, settle, dst):
    """Копирует дамп в dst, только если он целый. Возвращает (info, None) или (None, причина)."""
    if os.path.lexists(src[:-len(".gz")]):
        return None, "рядом есть .sql, дамп ещё пишется"
    try:
        st1 = os.lstat(src)
    except OSError as e:
        return None, f"не читается: {e}"
    if not stat.S_ISREG(st1.st_mode):
        return None, "не обычный файл"
    time.sleep(settle)
    try:
        st2 = os.lstat(src)
    except OSError as e:
        return None, f"не читается: {e}"
    if _sig(st2) != _sig(st1):
        return None, "размер или время менялись за время проверки (пишется)"
    try:
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        return None, f"не открылся как обычный файл: {e}"
    try:
        with os.fdopen(fd, "rb") as inp:
            if not stat.S_ISREG(os.fstat(inp.fileno()).st_mode):
                return None, "не обычный файл"
            with open(dst, "wb") as out:
                shutil.copyfileobj(inp, out, MB)
                out.flush()
                os.fsync(out.fileno())
    except OSError as e:
        return None, f"не копируется: {e}"
    try:
        st3 = os.lstat(src)
    except OSError as e:
        return None, f"не читается после копии: {e}"
    if _sig(st3) != _sig(st1):
        return None, "менялся во время копирования"
    try:
        info = _walk_dump(dst)
    except (OSError, EOFError, ValueError, zlib.error) as e:
        return None, f"не распаковывается (обрыв или битый gzip): {e}"
    if not info["whole"]:
        return None, info["reason"]
    info["mtime_ts"] = st1.st_mtime
    info["mtime"] = dt.datetime.fromtimestamp(st1.st_mtime).isoformat(timespec="seconds")
    return info, None


def _newest_dump_size(d):
    try:
        names = sorted((n for n in os.listdir(d) if DUMP_RE.match(n)), reverse=True)
    except OSError:
        return 0
    return os.path.getsize(os.path.join(d, names[0])) if names else 0


def pick_dump(dbcfg, tmpdir):
    """Берёт самый свежий целый дамп. Свежие нецелые пропускает и пишет об этом в notes."""
    d = dbcfg["backups_dir"]
    if not os.path.isdir(d):
        raise BackupError(f"папка дампов Paperclip не найдена: {d}", category=CAT_DB)
    names = sorted((n for n in os.listdir(d) if DUMP_RE.match(n)), reverse=True)
    if not names:
        raise BackupError(f"в {d} нет дампов paperclip-*.sql.gz", category=CAT_DB)
    notes = []
    for i, name in enumerate(names):
        src = os.path.join(d, name)
        dst = os.path.join(tmpdir, f"cand-{i}.sql.gz")
        info, why = _take_dump(src, dbcfg["settle_seconds"], dst)
        if info is None:
            notes.append(f"{name}: не целый, {why}")
            if os.path.lexists(dst):
                os.remove(dst)
            continue
        age_h = (time.time() - info["mtime_ts"]) / 3600
        if age_h > dbcfg["max_age_hours"]:
            raise BackupError(f"самый свежий целый дамп {name} старше {dbcfg['max_age_hours']} ч "
                              f"(возраст {age_h:.1f} ч): Paperclip, видимо, перестал писать копии",
                              category=CAT_DB)
        if notes:
            notes.append(f"взят {name}: более свежие дампы не целые")
        info.update(name=name, tmp=dst, notes=notes)
        return info
    raise BackupError("целых дампов нет: " + "; ".join(notes[:5]), category=CAT_DB)


# ---------------------------------------------------------------- хранилище объектов

class _HashingReader:
    """Отдаёт tarfile байты файла и считает sha256 ровно того, что ушло в архив."""

    def __init__(self, fh):
        self.fh = fh
        self.h = hashlib.sha256()
        self.size = 0

    def read(self, n=-1):
        data = self.fh.read(n)
        self.h.update(data)
        self.size += len(data)
        return data


def _open_source(path):
    """Открывает файл источника: без следования симлинкам и без зависания на FIFO.
    Не обычный файл или симлинк = ошибка, не копия."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise BackupError(f"не могу открыть {path} как обычный файл (подмена симлинком?): {e}")
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise BackupError(f"{path} не обычный файл, пропускаю как подмену")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def _is_sqlite(path):
    with _open_source(path) as f:
        return f.read(16) == SQLITE_MAGIC


def _sqlite_copy(src, dst):
    # открываем источник через O_NOFOLLOW и отдаём sqlite тот же самый inode по /proc/self/fd
    with _open_source(src) as f:
        uri = "file:" + urllib.parse.quote(f"/proc/self/fd/{f.fileno()}") + "?mode=ro"
        try:
            s = sqlite3.connect(uri, uri=True)
            d = sqlite3.connect(dst)
            try:
                s.backup(d)
            finally:
                d.close()
                s.close()
        except sqlite3.Error as e:
            raise BackupError(f"не смог скопировать SQLite-файл {src}: {e}")


def _place_object(dest, tmp, sha, size):
    """Переносит готовый tmp в objects/<xx>/<sha>. Если такой объект уже есть с тем же размером — не пишет."""
    _ensure_dir(os.path.join(dest, OBJ_DIR))
    d = os.path.join(dest, OBJ_DIR, sha[:2])
    _ensure_dir(d)
    target = os.path.join(d, sha)
    if os.path.isfile(target) and not os.path.islink(target) and os.path.getsize(target) == size:
        os.remove(tmp)
        return False
    os.replace(tmp, target)
    return True


def _store_file(dest, tmpdir, path):
    """Копирует файл в хранилище по sha256. Хэш считается по тому, что реально записано.
    Возвращает (sha256, размер, данные или None). Данные отдаются только для файлов до SECRET_READ_LIMIT."""
    with _open_source(path) as f:
        keep = os.fstat(f.fileno()).st_size <= SECRET_READ_LIMIT
        h = hashlib.sha256()
        size = 0
        buf = [] if keep else None
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=tmpdir)
        out = os.fdopen(fd, "wb")
        try:
            for chunk in iter(lambda: f.read(MB), b""):
                out.write(chunk)
                h.update(chunk)
                size += len(chunk)
                if buf is not None:
                    buf.append(chunk)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            os.chmod(tmp, 0o600)
            sha = h.hexdigest()
            _place_object(dest, tmp, sha, size)
        except BaseException:
            if not out.closed:
                out.close()
            if os.path.lexists(tmp):
                os.remove(tmp)
            raise
    return sha, size, (b"".join(buf) if buf is not None else None)


def _add_member(tar, arcname, data, mtime):
    ti = tarfile.TarInfo(arcname)
    ti.size = len(data)
    ti.mtime = int(mtime)
    ti.mode = 0o600
    tar.addfile(ti, io.BytesIO(data))


def _build_store(files, skipped, tmpdir, dest, db, now):
    entries = []
    for item in files:
        arc = f"files/{item['source']}/{item['rel']}"
        use = item["full"]
        try:
            if _is_sqlite(use):
                use = os.path.join(tmpdir, f"sqlite-{len(entries)}.db")
                _sqlite_copy(item["full"], use)
            sha, size, data = _store_file(dest, tmpdir, use)
        except OSError as e:
            raise BackupError(f"не могу прочитать файл {item['full']}: {e}")
        secret = item["by_name"] or (data is not None and bool(find_secrets(item["rel"], data)))
        entries.append({"source": item["source"], "path": item["rel"], "archive": arc,
                        "size": size, "sha256": sha, "secret": bool(secret)})
    db_entry = None
    if db is not None:
        arc = "db/" + db["name"]
        try:
            sha, size, _ = _store_file(dest, tmpdir, db["tmp"])
        except OSError as e:
            raise BackupError(f"не могу прочитать дамп: {e}")
        db_entry = {"path": arc, "name": db["name"], "mtime": db["mtime"], "size": size,
                    "sha256": sha, "tables": db["tables"], "issues": db["issues"],
                    "notes": db["notes"]}
    return {
        "created": now.isoformat(timespec="seconds"),
        "secret": True,
        "files_count": len(entries),
        "files": entries,
        "skipped": skipped,
        "db": db_entry,
    }


def _write_snapshot_file(target, manifest):
    """manifest -> target.json.gz (атомарно), потом .sha256. .sha256 — последним."""
    data = gzip.compress(json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"), mtime=0)
    _atomic_write(target, data)
    _write_sha(target)


# ---------------------------------------------------------------- ротация и уборка объектов

def rotate_dir(d, pattern=ARCHIVE_RE, good=_is_good, marked=False):
    """Оставляет: самую свежую годную; самую свежую в каждый из 7 последних дней с копиями;
    в каждую из 4 последних ISO-недель с копиями; в каждый из 3 последних месяцев с копиями;
    при marked — самую свежую годную с маркером .ok. Битые не считает и не трогает."""
    goods = [p for p in _list_archives(d, pattern) if good(p)]
    if not goods:
        return []
    keep = {goods[-1]}
    by_day, by_week, by_month = {}, {}, {}
    for p in goods:  # по возрастанию, поэтому последняя запись = самая свежая
        t = _archive_time(p)
        by_day[t.date()] = p
        by_week[t.isocalendar()[:2]] = p
        by_month[(t.year, t.month)] = p
    for k in sorted(by_day, reverse=True)[:DAYS_KEEP]:
        keep.add(by_day[k])
    for k in sorted(by_week, reverse=True)[:WEEKS_KEEP]:
        keep.add(by_week[k])
    for k in sorted(by_month, reverse=True)[:MONTHS_KEEP]:
        keep.add(by_month[k])
    if marked:
        ok = [p for p in goods if os.path.isfile(p + OK_SUFFIX)]
        if ok:
            keep.add(ok[-1])
    removed = []
    for p in goods:
        if p not in keep:
            _remove_copy(p)
            removed.append(os.path.basename(p))
    return removed


def gc_objects(dest):
    """Удаляет объекты, на которые не ссылается ни одна оставшаяся копия.
    Если хоть одна копия в папке битая или не читается — ничего не удаляет и пишет предупреждение."""
    snaps = _list_archives(_snap_dir(dest), SNAP_RE)
    broken, refs, good = [], set(), 0
    for p in snaps:
        if not _snapshot_good(p):
            broken.append(os.path.basename(p))
            continue
        good += 1
        refs |= {sha for _, sha, _ in _refs(_load_snapshot(p))}
    if broken:
        return 0, [f"объекты НЕ чищу: битые копии {', '.join(broken)}; почини или удали их"]
    if not good:
        return 0, ["объекты НЕ чищу: нет ни одного годного снимка"]
    odir = os.path.join(dest, OBJ_DIR)
    removed = 0
    if os.path.isdir(odir):
        for sub in os.listdir(odir):
            sp = os.path.join(odir, sub)
            if not os.path.isdir(sp) or os.path.islink(sp):
                continue
            for n in os.listdir(sp):
                if n not in refs:
                    os.remove(os.path.join(sp, n))
                    removed += 1
            if not os.listdir(sp):
                os.rmdir(sp)
    return removed, []


def _legacy_copies(dest):
    if not os.path.isdir(dest):
        return []
    return sorted(n for n in os.listdir(dest) if ARCHIVE_RE.match(n))


def _clean_leftovers(d):
    """Удаляет .tmp-* (файлы и папки) от убитого запуска: там может лежать дамп."""
    if not d or not os.path.isdir(d):
        return
    for n in os.listdir(d):
        if not n.startswith(".tmp-"):
            continue
        p = os.path.join(d, n)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        else:
            os.remove(p)


def _clean_unfinished_snapshots(d):
    """Удаляет снимки без .sha256: запуск выключили до конца записи. Вызывать только под lock.
    Снимок с .sha256, который не совпал, не трогает."""
    for p in _list_archives(d, SNAP_RE):
        if not os.path.lexists(p + SHA_SUFFIX):
            os.remove(p)


# ---------------------------------------------------------------- второе место (шифрование)

class _EncryptError(BackupError):
    pass


def _tar_add_object(dest, tar, arc, sha, size):
    p = _obj_path(dest, sha)
    try:
        if not os.path.isfile(p) or os.path.islink(p):
            raise BackupError(f"объект {sha} не найден в хранилище")
        with _open_source(p) as f:
            if os.fstat(f.fileno()).st_size != size:
                raise BackupError(f"объект {sha} не сходится по размеру с manifest")
            ti = tarfile.TarInfo(arc)
            ti.size = size
            ti.mtime = int(time.time())
            ti.mode = 0o600
            reader = _HashingReader(f)
            tar.addfile(ti, reader)
    except OSError as e:
        raise BackupError(f"не могу прочитать объект {sha}: {e}")
    if reader.h.hexdigest() != sha:
        raise BackupError(f"объект {sha} не сходится с manifest по sha256")


def _encrypt_stream(dest, m, cmd, out_path):
    """Поток tar.gz полной копии (files/, db/, manifest.json) из объектов — в stdin encrypt_cmd,
    результат в out_path. Открытого архива на диске нет."""
    with open(out_path, "wb") as out, tempfile.TemporaryFile() as errf:
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=out, stderr=errf)
        except OSError as e:
            raise BackupError(f"не могу запустить encrypt_cmd ({cmd[0]}): {e}")
        err, broke = None, False
        try:
            with tarfile.open(fileobj=p.stdin, mode="w|gz") as tar:
                for e in m["files"]:
                    _tar_add_object(dest, tar, e["archive"], e["sha256"], e["size"])
                if m["db"] is not None:
                    _tar_add_object(dest, tar, m["db"]["path"], m["db"]["sha256"], m["db"]["size"])
                _add_member(tar, MANIFEST, json.dumps(m, ensure_ascii=False, indent=1).encode("utf-8"),
                            time.time())
        except BackupError as e:
            err = e
        except OSError:
            broke = True  # encrypt_cmd закрыл вход раньше времени; причину покажет код выхода
        finally:
            try:
                p.stdin.close()
            except OSError:
                broke = True
            rc = p.wait()
        errf.seek(0)
        text = errf.read().decode(errors="replace").strip()[:300]
    if err is not None:
        raise err
    if rc != 0:
        raise BackupError(f"encrypt_cmd завершился с кодом {rc}: {text}")
    if broke:
        raise BackupError("encrypt_cmd закрыл вход раньше времени, результат не годен")


def _send_second(dest, snap, sec):
    """Шифрует полную копию через encrypt_cmd и кладёт .tar.gz.enc во вторую папку.
    Открытый архив во вторую папку не копируется никогда."""
    second = sec["dir"]
    _ensure_dir(second)
    name = os.path.basename(snap)[:-len(SNAP_SUFFIX)] + ".tar.gz" + ENC_SUFFIX
    target = os.path.join(second, name)
    if os.path.lexists(target):
        raise BackupError(f"во второй папке уже есть {name}")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=second)
    os.close(fd)
    try:
        _encrypt_stream(dest, _load_snapshot(snap), sec["encrypt_cmd"], tmp)
        if os.path.getsize(tmp) == 0:
            raise BackupError("encrypt_cmd вернул пустой результат")
        with open(tmp, "rb") as f:
            head = f.read(ENC_HEAD)
        if head[:2] == b"\x1f\x8b":
            raise BackupError("результат encrypt_cmd похож на незашифрованный gzip, отказ")
        found = find_secrets(name, head)
        if found:
            raise BackupError("в результате encrypt_cmd найдено незашифрованное (" + ", ".join(found) +
                              "), отказ")
        os.chmod(tmp, 0o600)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, target)
        _fsync_path(second)
        _write_sha(target)
    except BaseException:
        if os.path.lexists(tmp):
            os.remove(tmp)
        if os.path.lexists(target) and _read_sha(target + SHA_SUFFIX) is None:
            os.remove(target)
        raise
    return name


# ---------------------------------------------------------------- run

def run(cfg, now=None):
    now = now or dt.datetime.now()
    done = {"name": None}
    try:
        res = _run(cfg, now, done)
    except BaseException as e:
        _run_failed_status(cfg, now, done, e)
        raise
    _status_update(cfg, last_attempt=_iso(now), last_success=_iso(now), copy=res["name"],
                   code=0, reason=REASON_OK)
    return res


def _run(cfg, now, done):
    dest = cfg["dest"]
    sec = cfg["second"]
    _check_placement(cfg)
    files, skipped = preflight(cfg)  # до любых записей
    db_est = _newest_dump_size(cfg["db"]["backups_dir"]) if cfg["db"] else 0
    prev = _prev_files(dest)
    new_bytes = sum(f["size"] for f in files if (f["source"], f["rel"], f["size"]) not in prev) + db_est
    _check_free(cfg, new_bytes)
    legacy = _legacy_copies(dest)
    _ensure_dir(dest)
    with _Lock(dest):
        _clean_leftovers(dest)
        _clean_leftovers(_snap_dir(dest))
        _clean_unfinished_snapshots(_snap_dir(dest))
        if sec and sec["encrypt_cmd"]:
            _clean_leftovers(sec["dir"])
        tmpdir = tempfile.mkdtemp(prefix=".tmp-", dir=dest)
        os.chmod(tmpdir, 0o700)
        final = None
        try:
            db = pick_dump(cfg["db"], tmpdir) if cfg["db"] else None
            manifest = _build_store(files, skipped, tmpdir, dest, db, now)
            os.sync()
            name = "paperclip-" + now.strftime(TIME_FMT) + SNAP_SUFFIX
            _ensure_dir(_snap_dir(dest))
            final = os.path.join(_snap_dir(dest), name)
            if os.path.lexists(final):
                raise BackupError(f"копия с таким именем уже есть: {name}")
            _write_snapshot_file(final, manifest)
            if not _snapshot_good(final):
                raise BackupError("после записи копия не сошлась по sha256")
            done["name"] = name
        except BaseException:
            if final and os.path.lexists(final) and not os.path.lexists(final + SHA_SUFFIX):
                os.remove(final)
            raise
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        removed = rotate_dir(_snap_dir(dest), SNAP_RE, _snapshot_good, marked=True)
        gc_n, gc_warn = gc_objects(dest)
        second_name, removed_second = None, []
        if sec:
            try:
                if not sec["encrypt_cmd"]:
                    raise BackupError("во вторую папку (second) без encrypt_cmd: без шифрования наружу не "
                                      f"отправляю. Локальная копия {name} сделана и оставлена.")
                second_name = _send_second(dest, final, sec)
            except BaseException as e:
                e.category = CAT_SECOND
                raise
            removed_second = rotate_dir(sec["dir"], ENC_RE)
    secret_files = sum(1 for e in manifest["files"] if e["secret"])
    return {"name": name, "files_count": manifest["files_count"], "skipped": len(manifest["skipped"]),
            "secret_files": secret_files,
            "db": None if db is None else {"name": db["name"], "tables": db["tables"],
                                           "issues": db["issues"], "notes": db["notes"]},
            "removed": removed, "gc": gc_n, "gc_warn": gc_warn, "legacy": legacy,
            "second": second_name, "removed_second": removed_second}


def _iso(t):
    return t.isoformat(timespec="seconds")


def _run_failed_status(cfg, now, done, exc):
    if isinstance(exc, KeyboardInterrupt):
        reason = REASON_INTERRUPT
    else:
        cat = getattr(exc, "category", None)
        if cat in REASON_BY_CAT:
            reason = REASON_BY_CAT[cat]
        elif done["name"]:
            reason = REASON_BY_CAT[CAT_AFTER]
        else:
            reason = REASON_OTHER
    changes = {"last_attempt": _iso(now), "code": 1, "reason": reason}
    if done["name"]:
        changes.update(copy=done["name"], last_success=_iso(now))
    _status_update(cfg, **changes)


def rotate_all(cfg):
    dest = cfg["dest"]
    out = {"dest": rotate_dir(_snap_dir(dest), SNAP_RE, _snapshot_good, marked=True)}
    gc_n, gc_warn = gc_objects(dest)
    out["gc"] = gc_n
    out["warn"] = gc_warn
    if cfg["second"]:
        out["second"] = rotate_dir(cfg["second"]["dir"], ENC_RE)
    return out


def rotate(cfg):
    _ensure_dir(cfg["dest"])
    with _Lock(cfg["dest"]):
        return rotate_all(cfg)


# ---------------------------------------------------------------- verify

def _nobody():
    """Под root: пользователь nobody (initdb и pg_ctl root не запускает), иначе None."""
    if os.geteuid() != 0:
        return None
    import pwd
    try:
        return pwd.getpwnam("nobody")
    except KeyError:
        raise BackupError("под root нужен пользователь nobody для проверки базы")


def _pg_env():
    """Окружение без всех PG*-переменных (PGPASSWORD, PGHOST, PGPORT и т.п.)."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}


def _pg_tool(pg_bin, tool, args, cwd, who):
    exe = os.path.join(pg_bin, tool)
    if not os.path.isfile(exe):
        raise BackupError(f"нет {exe}")
    kw = {"cwd": cwd, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if who is None:
        kw["env"] = _pg_env()
    else:
        kw["env"] = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": cwd}
        kw.update(user=who.pw_uid, group=who.pw_gid, extra_groups=[])
    try:
        p = subprocess.run([exe] + args, **kw)
    except OSError as e:
        raise BackupError(f"не могу запустить {exe}: {e}")
    if p.returncode != 0:
        raise BackupError(f"{tool} упал (код {p.returncode}): {p.stderr.decode(errors='replace')[-300:]}")
    return p.stdout.decode(errors="replace")


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _check_port(port):
    if port == PG_FORBIDDEN_PORT:
        raise BackupError(f"порт {port} занят Paperclip и здесь запрещён, временный кластер на нём не поднимаю")


def _mask(text):
    """Значения из сообщения об ошибке Postgres убираем: в кавычках и в скобках."""
    return re.sub(r"\"[^\"]*\"|'[^']*'|\([^)]*\)", "(...)", text)[:300]


class _PgConn:
    """Минимальный клиент протокола Postgres 3.0: unix-сокет, trust, простой запрос."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(PG_TIMEOUT)
        try:
            self.sock.connect(path)
            body = struct.pack("!I", 196608) + b"user\x00postgres\x00database\x00postgres\x00\x00"
            self._send(struct.pack("!I", len(body) + 4) + body)
            while True:
                t, body = self._msg()
                if t == b"R":
                    if struct.unpack("!I", body[:4])[0] != 0:
                        raise BackupError("временный Postgres просит пароль, а должен пускать без него")
                elif t == b"E":
                    raise self._error(body)
                elif t == b"Z":
                    break
        except OSError as e:
            self.sock.close()
            raise BackupError(f"не подключился к временному Postgres: {e}")
        except BackupError:
            self.sock.close()
            raise

    def _send(self, data):
        try:
            self.sock.sendall(data)
        except OSError as e:
            raise BackupError(f"соединение с временным Postgres: {e}")

    def _recv(self, n):
        buf = bytearray()
        try:
            while len(buf) < n:
                chunk = self.sock.recv(n - len(buf))
                if not chunk:
                    raise BackupError("соединение с временным Postgres оборвалось")
                buf += chunk
        except OSError as e:
            raise BackupError(f"соединение с временным Postgres: {e}")
        return bytes(buf)

    def _msg(self):
        t = self._recv(1)
        ln = struct.unpack("!I", self._recv(4))[0]
        return t, self._recv(ln - 4)

    @staticmethod
    def _row(body):
        n = struct.unpack("!H", body[:2])[0]
        pos, out = 2, []
        for _ in range(n):
            ln = struct.unpack("!i", body[pos:pos + 4])[0]
            pos += 4
            if ln < 0:
                out.append(None)
            else:
                out.append(body[pos:pos + ln].decode("utf-8", "replace"))
                pos += ln
        return out

    @staticmethod
    def _error(body):
        fields, pos = {}, 0
        while pos < len(body) and body[pos] != 0:
            code = chr(body[pos])
            end = body.index(b"\x00", pos + 1)
            fields[code] = body[pos + 1:end].decode("utf-8", "replace")
            pos = end + 1
        return BackupError(f"Postgres: {_mask(fields.get('M', 'ошибка без текста'))} "
                           f"(SQLSTATE {fields.get('C', '?')})")

    def query(self, sql):
        data = sql.encode("utf-8") + b"\x00"
        self._send(b"Q" + struct.pack("!I", len(data) + 4) + data)
        rows, err = [], None
        while True:
            t, body = self._msg()
            if t == b"D":
                rows.append(self._row(body))
            elif t == b"E":
                err = self._error(body)
            elif t == b"Z":
                break
        if err is not None:
            raise err
        return rows

    def scalar(self, sql):
        return self.query(sql)[0][0]

    def close(self):
        try:
            self._send(b"X" + struct.pack("!I", 4))
        except BackupError:
            pass
        self.sock.close()


def _pg_check(pg_bin, dump, tables, issues):
    """Поднимает временный кластер (initdb + pg_ctl из pg_bin), заливает дамп, сверяет таблицы и задачи.
    Всегда останавливает сервер и удаляет папку."""
    if not os.path.isdir(pg_bin):
        raise BackupError(f"pg_bin не папка: {pg_bin}")
    who = _nobody()
    base = tempfile.mkdtemp(prefix="honor-pg-")
    os.chmod(base, 0o700)
    data = os.path.join(base, "data")
    sock = os.path.join(base, "sock")
    log = os.path.join(base, "log.txt")
    os.mkdir(sock)
    os.chmod(sock, 0o700)
    if who is not None:
        os.chown(base, who.pw_uid, who.pw_gid)
        os.chown(sock, who.pw_uid, who.pw_gid)
    started = False
    err = None
    try:
        _pg_tool(pg_bin, "initdb", ["-D", data, "-A", "trust", "-U", "postgres", "-E", "UTF8",
                                    "--locale=C"], base, who)
        port = _free_port()
        _check_port(port)
        with open(os.path.join(data, "postgresql.conf"), "a", encoding="utf-8") as f:
            f.write(f"\nlisten_addresses = ''\nport = {port}\nunix_socket_directories = '{sock}'\n")
        _pg_tool(pg_bin, "pg_ctl", ["-D", data, "-l", log, "-w", "-t", "60", "start"], base, who)
        started = True
        conn = _PgConn(os.path.join(sock, f".s.PGSQL.{port}"))
        try:
            n = [0]

            def exec_piece(body):
                n[0] += 1
                try:
                    conn.query(body)
                except BackupError as e:
                    raise BackupError(f"кусок {n[0]} дампа не выполнился: {e}")

            _walk_dump(dump, on_piece=exec_piece)
            got_t = int(conn.scalar("SELECT count(*) FROM information_schema.tables WHERE "
                                    "table_schema NOT IN ('pg_catalog', 'information_schema') "
                                    "AND table_type = 'BASE TABLE'"))
            got_i = int(conn.scalar("SELECT count(*) FROM public.issues"))
        finally:
            conn.close()
        if got_t != tables:
            raise BackupError(f"в поднятой базе таблиц {got_t}, в manifest {tables}")
        if got_i != issues:
            raise BackupError(f"в поднятой базе задач {got_i}, в manifest {issues}")
        return got_t, got_i
    except BaseException as e:
        err = e
        raise
    finally:
        problem = _pg_cleanup(pg_bin, data, base, who, started)
        if problem:
            if isinstance(err, BackupError):
                # исходная ошибка остаётся в тексте, добавляем, что папка осталась
                raise BackupError(f"{err}. {problem}") from err
            if err is None:
                raise BackupError(problem)
            err.add_note(problem)


def _pg_cleanup(pg_bin, data, base, who, started):
    """Гасит временный сервер и удаляет папку. Если postmaster.pid остался, папку не трогаем.
    Возвращает текст проблемы или None (папка удалена)."""
    pid_file = os.path.join(data, "postmaster.pid")
    if started:
        try:
            _pg_tool(pg_bin, "pg_ctl", ["-D", data, "-m", "fast", "-w", "stop"], base, who)
        except BackupError:
            pass
    if os.path.exists(pid_file):
        try:
            _pg_tool(pg_bin, "pg_ctl", ["-D", data, "-m", "immediate", "-w", "stop"], base, who)
        except BackupError:
            pass
    if os.path.exists(pid_file):
        return f"временный Postgres не остановился (postmaster.pid остался), папка НЕ удалена: {base}"
    shutil.rmtree(base, ignore_errors=True)
    return None


def _check_objects(dest, m):
    """Перечитывает КАЖДЫЙ объект, на который ссылается копия: есть ли, размер и sha256.
    Плохой объект переименовывается в <sha>.bad (следующий run запишет его заново).
    Все плохие и отсутствующие перечисляет одной ошибкой."""
    by_key = {}
    for label, sha, size in _refs(m):
        by_key.setdefault((sha, size), []).append(label)
    bad = []
    for (sha, size), labels in sorted(by_key.items()):
        p = _obj_path(dest, sha)
        if not os.path.isfile(p) or os.path.islink(p):
            bad.append((labels, f"объект {sha} отсутствует"))
            continue
        if os.path.getsize(p) != size or _sha256(p) != sha:
            os.replace(p, p + BAD_SUFFIX)
            bad.append((labels, f"объект {sha} испорчен (размер или sha256 не сходятся), "
                                f"переименован в {sha}{BAD_SUFFIX}"))
    if bad:
        lines = [f"  - {', '.join(labels)}: {why}" for labels, why in bad]
        raise BackupError("в копии плохие или отсутствующие объекты:\n" + "\n".join(lines)
                          + f"\nвсего {len(bad)}")
    return len(by_key)


def _write_marker(snap, snap_sha):
    text = (f"проверено {dt.datetime.now().isoformat(timespec='seconds')}\n"
            f"sha256 {snap_sha}\n")
    _atomic_write(snap + OK_SUFFIX, text.encode("utf-8"))


def _drop_marker(snap):
    if os.path.lexists(snap + OK_SUFFIX):
        os.remove(snap + OK_SUFFIX)


def _verify_one(cfg, snap):
    dest = cfg["dest"]
    name = os.path.basename(snap)
    if not _snapshot_good(snap):
        raise BackupError(f"самая свежая копия {name} битая или без sha256; на старую не откатываюсь")
    m = _load_snapshot(snap)
    if m.get("secret") is not True:
        raise BackupError("в manifest нет пометки secret: true")
    if m.get("files_count") != len(m["files"]):
        raise BackupError(f"состав копии не совпадает с manifest: files_count {m.get('files_count')}, "
                          f"записей {len(m['files'])}")
    checked = _check_objects(dest, m)
    secret_files = sum(1 for e in m["files"] if e["secret"])
    lines = [f"копия {name}: sha256 ок, файлов {m['files_count']}, с секретами {secret_files}, "
             f"объектов проверено {checked}"]
    db = m["db"]
    if db is None:
        lines.append("базы в копии нет (db не задан в конфиге)")
    else:
        dump = _obj_path(dest, db["sha256"])
        try:
            info = _walk_dump(dump)
        except (OSError, EOFError, ValueError, zlib.error) as e:
            raise BackupError(f"дамп базы не распаковывается: {e}")
        if not info["whole"]:
            raise BackupError(f"дамп базы в копии не целый: {info['reason']}")
        if info["tables"] != db["tables"]:
            raise BackupError(f"таблиц в дампе {info['tables']}, в manifest {db['tables']}")
        if info["issues"] != db["issues"]:
            raise BackupError(f"задач в дампе {info['issues']}, в manifest {db['issues']}")
        lines.append(f"дамп {db['name']}: таблиц {info['tables']}, задач {info['issues']}, совпало с manifest")
        if cfg["pg_bin"]:
            t, i = _pg_check(cfg["pg_bin"], dump, db["tables"], db["issues"])
            lines.append(f"база поднята в Postgres: таблиц {t}, задач {i}, совпало")
        else:
            lines.append("база не поднималась (нет pg_bin), сверены строки дампа")
    _write_marker(snap, _sha256(snap))
    lines.append(f"маркер проверки записан: {name}{OK_SUFFIX}")
    return lines


def verify(cfg):
    try:
        lines, newest = _verify_newest(cfg)
    except BaseException:
        _status_update(cfg, verify_code=1)
        raise
    _status_update(cfg, verify_code=0, last_verified_copy=os.path.basename(newest),
                   last_verified=_iso(_archive_time(newest)))
    return lines


def _verify_newest(cfg):
    dest = cfg["dest"]
    snaps = _list_archives(_snap_dir(dest), SNAP_RE)
    if not snaps:
        raise BackupError(f"в {dest} нет копий")
    newest = snaps[-1]
    with _Lock(dest):
        try:
            return _verify_one(cfg, newest), newest
        except BackupError:
            _drop_marker(newest)
            raise


# ---------------------------------------------------------------- status

def status(cfg, now=None):
    """Одна строка и код: 0 — проверенная копия не старше 36 ч, 1 — иначе. Ничего не пишет, lock не берёт."""
    now = now or dt.datetime.now()
    best = None
    for p in reversed(_list_archives(_snap_dir(cfg["dest"]), SNAP_RE)):
        if os.path.isfile(p + OK_SUFFIX) and _snapshot_good(p):
            best = p
            break
    if best is None:
        return 1, "ПЛОХО: нет проверенной копии (нужны маркер .ok и годный снимок), запусти verify"
    t = _archive_time(best)
    age = (now - t).total_seconds() / 3600
    text = f"проверенная копия {os.path.basename(best)}, создана {t:%Y-%m-%d %H:%M:%S}, возраст {age:.1f} ч"
    if age > STALE_HOURS:
        return 1, f"ПЛОХО: {text}, старше {STALE_HOURS} ч"
    return 0, f"OK: {text}"


# ---------------------------------------------------------------- файл статуса (status_file)

class _StatusBad(Exception):
    pass


def _status_prev(path):
    """Прежний файл статуса (только известные ключи). Нет или битый — пусто."""
    try:
        obj = _read_status_file(path)
    except (OSError, _StatusBad):
        return {}
    return {k: obj[k] for k in STATUS_KEYS if k in obj}


def _write_status(path, changes):
    """Атомарно: tmp в той же папке, 0644 явно, fsync, os.replace. Прочие ключи сохраняются."""
    data = {k: None for k in STATUS_KEYS}
    data.update(_status_prev(path))
    data.update(changes)
    body = (json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")
    folder = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".status-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.remove(tmp)
        raise
    _fsync_path(folder)


def _status_update(cfg, **changes):
    """Сбой записи не меняет исход run/verify: только короткое предупреждение без трассировки."""
    path = cfg.get("status_file")
    if not path:
        return
    try:
        _write_status(path, changes)
    except Exception as e:
        why = getattr(e, "strerror", None) or "ошибка записи"
        print(f"предупреждение: файл статуса не записан: {why}", file=sys.stderr)


def _read_status_file(path):
    """Только обычный файл, без симлинков и FIFO, не больше STATUS_MAX байт."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise _StatusBad()
        if os.fstat(f.fileno()).st_size > STATUS_MAX:
            raise _StatusBad()
        raw = f.read(STATUS_MAX + 1)
    if len(raw) > STATUS_MAX:
        raise _StatusBad()
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _StatusBad()
    if not isinstance(obj, dict):
        raise _StatusBad()
    return obj


def _check_status(st):
    """Проверка типов полей. Возвращает значения: даты — datetime, имена и причины — как есть."""
    def when(x):
        if x is None:
            return None
        if not isinstance(x, str):
            raise _StatusBad()
        try:
            d = dt.datetime.fromisoformat(x)
        except ValueError:
            raise _StatusBad()
        if d.tzinfo is not None:
            raise _StatusBad()
        return d

    def name(x):
        if x is None:
            return None
        if not isinstance(x, str) or not SNAP_RE.fullmatch(x):
            raise _StatusBad()
        return x

    def code(x):
        if x is None:
            return None
        if isinstance(x, bool) or not isinstance(x, int) or x not in (0, 1):
            raise _StatusBad()
        return x

    def reason(x):
        if x is None:
            return None
        if not isinstance(x, str) or x not in STATUS_REASONS:
            raise _StatusBad()
        return x

    st = {k: st.get(k) for k in STATUS_KEYS}
    return {
        "copy": name(st["copy"]),
        "last_success": when(st["last_success"]),
        "last_attempt": when(st["last_attempt"]),
        "code": code(st["code"]),
        "reason": reason(st["reason"]),
        "last_verified_copy": name(st["last_verified_copy"]),
        "last_verified": when(st["last_verified"]),
        "verify_code": code(st["verify_code"]),
    }


def _status_file_line(path, now):
    label = os.path.basename(os.path.dirname(os.path.abspath(path)))
    try:
        v = _check_status(_read_status_file(path))
    except FileNotFoundError:
        return 1, f"{label}: ПЛОХО: файла статуса нет"
    except PermissionError:
        return 1, f"{label}: ПЛОХО: файл статуса не читается"
    except (_StatusBad, OSError):
        return 1, f"{label}: ПЛОХО: файл статуса битый или неверный"
    if v["last_verified_copy"] is None or v["last_verified"] is None:
        return 1, f"{label}: ПЛОХО: нет проверенной копии"
    age = (now - v["last_verified"]).total_seconds() / 3600
    if age > STALE_HOURS:
        return 1, f"{label}: ПЛОХО: проверенная копия старше {STALE_HOURS} ч"
    if v["verify_code"] != 0:
        return 1, f"{label}: ПЛОХО: последняя проверка не прошла или её не было"
    text = (f"OK: проверенная копия {v['last_verified_copy']}, "
            f"создана {v['last_verified']:%Y-%m-%d %H:%M:%S}, возраст {age:.1f} ч")
    if v["code"] not in (0, None):
        text += f", последняя попытка не удалась: {v['reason'] or 'причина не записана'}"
    return 0, f"{label}: {text}"


def status_files(paths, now=None):
    """Строка на файл статуса. Код 1, если хоть один файл плохой. Чужой текст из файла не печатается."""
    now = now or dt.datetime.now()
    code, lines = 0, []
    for p in paths:
        c, line = _status_file_line(p, now)
        code = max(code, c)
        lines.append(line)
    return code, lines


# ---------------------------------------------------------------- restore

def _newest_snapshot(d):
    snaps = _list_archives(_snap_dir(d), SNAP_RE)
    return snaps[-1] if snaps else None


def _copy_object(dest, sha, size, out_path):
    """Копирует объект в out_path (0600), сверяя sha256 и размер того, что записано."""
    p = _obj_path(dest, sha)
    h, n = hashlib.sha256(), 0
    with _open_source(p) as src:
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            for chunk in iter(lambda: src.read(MB), b""):
                out.write(chunk)
                h.update(chunk)
                n += len(chunk)
    if n != size or h.hexdigest() != sha:
        raise BackupError(f"объект {sha} не сходится с manifest (размер или sha256)")


def _undo_restore(target, created):
    if created:
        shutil.rmtree(target, ignore_errors=True)
        return
    for n in os.listdir(target):
        p = os.path.join(target, n)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p, ignore_errors=True)
        else:
            os.remove(p)


def restore(cfg, to, archive=None):
    if not to:
        raise BackupError("нужен --to PATH")
    target = os.path.abspath(os.path.expanduser(to))
    if os.path.islink(target):
        raise BackupError(f"{target} — симлинк, восстанавливать туда нельзя")
    if os.path.lexists(target):
        if not os.path.isdir(target):
            raise BackupError(f"{target} существует и это не папка")
        if os.listdir(target):
            raise BackupError(f"{target} — непустая папка")
    real = os.path.realpath(target)
    home = _real("~")
    guards = [(f"источник «{s['name']}»", _real(s["path"]), "inside") for s in cfg["sources"]]
    guards.append(("папка копий", _real(cfg["dest"]), "inside"))
    if cfg["second"]:
        guards.append(("вторая папка копий", _real(cfg["second"]["dir"]), "inside"))
    guards.append(("домашняя папка", home, "parent"))
    guards.append(("корень /", "/", "parent"))
    for label, base, mode in guards:
        if mode == "inside":
            bad = _within(real, base) or _within(base, real)
        else:  # путь совпадает с базой или является её родителем
            bad = _within(base, real)
        if bad:
            raise BackupError(f"нельзя восстановить в {to}: путь совпадает, внутри или содержит {label} ({base})")
    snap = os.path.abspath(archive) if archive else _newest_snapshot(cfg["dest"])
    if not snap or not os.path.isfile(snap):
        raise BackupError("копия для восстановления не найдена")
    if not _snapshot_good(snap):
        raise BackupError(f"копия {snap} битая или без sha256 — не восстанавливаю")
    m = _load_snapshot(snap)
    entries = [(e["archive"], e["sha256"], e["size"]) for e in m["files"]]
    if m["db"] is not None:
        entries.append((m["db"]["path"], m["db"]["sha256"], m["db"]["size"]))
    for arc, sha, _ in entries:
        _safe_arc(arc)
        if not os.path.isfile(_obj_path(cfg["dest"], sha)):
            raise BackupError(f"объект {sha} ({arc}) нет в хранилище, восстанавливать нечего")
    created = not os.path.lexists(target)
    old_umask = os.umask(0o077)
    try:
        os.makedirs(target, mode=0o700, exist_ok=True)
        os.chmod(target, 0o700)
        for arc, sha, size in entries:
            out = os.path.join(target, *arc.split("/"))
            os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
            _copy_object(cfg["dest"], sha, size, out)
        mpath = os.path.join(target, MANIFEST)
        fd = os.open(mpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(m, ensure_ascii=False, indent=1).encode("utf-8"))
    except (OSError, BackupError) as e:
        _undo_restore(target, created)
        raise BackupError(f"не получилось восстановить: {e}")
    finally:
        os.umask(old_umask)
    return target


# ---------------------------------------------------------------- CLI

def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description="Копия Paperclip")
    p.add_argument("--config", help="путь к config JSON (обязателен, кроме status --file)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="сделать копию")
    sub.add_parser("verify", help="проверить самую свежую копию")
    sub.add_parser("rotate", help="ротация копий и уборка объектов")
    st = sub.add_parser("status", help="одна строка: возраст последней проверенной копии")
    st.add_argument("--file", action="extend", nargs="+", metavar="PATH",
                    help="файлы status_file (можно несколько); без --config")
    r = sub.add_parser("restore", help="распаковать копию в новую папку")
    r.add_argument("--to", required=True, help="куда распаковать (папка не должна существовать или быть пустой)")
    r.add_argument("--archive", help="конкретный снимок (по умолчанию самый свежий)")
    args = p.parse_args(argv)
    if args.cmd == "status" and args.file:
        code, lines = status_files(args.file)
        for line in lines:
            print(line)
        return code
    if not args.config:
        p.error("нужен --config (без него работает только status --file)")
    try:
        if args.cmd == "status":
            try:
                code, line = status(load_config(args.config))
            except (BackupError, OSError) as e:
                code, line = 1, f"ПЛОХО: {e}"
            print(line.replace("\n", "; "))
            return code
        cfg = load_config(args.config)
        if args.cmd == "run":
            res = run(cfg)
            print(f"готово: {res['name']}, файлов {res['files_count']}, пропущено {res['skipped']}")
            if res["db"]:
                print(f"база: {res['db']['name']}, таблиц {res['db']['tables']}, задач {res['db']['issues']}")
                for note in res["db"]["notes"]:
                    print("внимание: " + note)
            else:
                print("база: не задана (db = null)")
            if res["secret_files"]:
                print(f"предупреждение: в копии {res['secret_files']} файлов с секретами "
                      "(значения не выводятся)")
            if res["removed"]:
                print("удалены старые копии: " + ", ".join(res["removed"]))
            if res["gc"]:
                print(f"удалено объектов без ссылок: {res['gc']}")
            for w in res["gc_warn"]:
                print("ВНИМАНИЕ: " + w)
            if res["legacy"]:
                print(f"ВНИМАНИЕ: старых копий в формате tar.gz в папке {len(res['legacy'])} "
                      "(не читаю и не удаляю)")
            if res["second"]:
                print(f"второе место: {res['second']}")
        elif args.cmd == "verify":
            for line in verify(cfg):
                print(line)
        elif args.cmd == "rotate":
            out = rotate(cfg)
            print("удалено: " + (", ".join(out["dest"] + out.get("second", [])) or "ничего"))
            print(f"удалено объектов без ссылок: {out['gc']}")
            for w in out["warn"]:
                print("ВНИМАНИЕ: " + w)
        elif args.cmd == "restore":
            print("распаковано в " + restore(cfg, args.to, args.archive))
    except BackupError as e:
        print(f"ОШИБКА: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"ОШИБКА: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("ОШИБКА: прервано, временные файлы убраны", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
