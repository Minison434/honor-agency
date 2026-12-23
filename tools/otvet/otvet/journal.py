"""Журнал событий: одна JSON-строка на событие, append + fsync, 0600. Замок data/lock.

В журнале нет текстов, имён и сырых id: только хэши sha256(соль+id)[:16].
"""

import contextlib
import fcntl
import hashlib
import json
import os
import secrets
from datetime import datetime, timezone

from .config import Refusal

FILE = "journal.jsonl"
LOCK = "lock"
SALT = "salt"
EVENTS = ("enabled", "disabled", "intent", "sent", "failed", "unknown",
          "rate", "denied", "forget")


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def parse_ts(text):
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise Refusal("журнал повреждён: плохая метка времени") from None
    if dt.tzinfo is None:
        raise Refusal("журнал повреждён: метка времени без пояса")
    return dt


class Journal:
    def __init__(self, data_dir, now):
        self.dir = data_dir
        self.path = os.path.join(data_dir, FILE)
        self.now = now

    def records(self):
        """Все записи. Битая строка (в т.ч. незаконченная последняя) — Refusal."""
        try:
            with open(self.path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            return []
        except OSError:
            raise Refusal("журнал не читается") from None
        if data and not data.endswith(b"\n"):
            raise Refusal("журнал повреждён: последняя строка не закончена")
        out = []
        for n, raw in enumerate(data.split(b"\n")[:-1], 1):
            try:
                obj = json.loads(raw.decode("utf-8"))
            except ValueError:
                raise Refusal("журнал повреждён: строка {} не разбирается".format(n)) from None
            if not isinstance(obj, dict) or obj.get("event") not in EVENTS:
                raise Refusal("журнал повреждён: строка {} не событие".format(n))
            parse_ts(obj.get("ts"))
            out.append(obj)
        return out

    def append(self, rec):
        rec = dict(rec)
        rec["ts"] = self.now().astimezone(timezone.utc).isoformat(timespec="seconds")
        line = (json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        os.makedirs(self.dir, exist_ok=True)
        new = not os.path.exists(self.path)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            view = memoryview(line)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        if new:
            _fsync_dir(self.dir)
        return rec


@contextlib.contextmanager
def lock(data_dir):
    """Yield True, если замок взят. Занят — yield False (тихий выход)."""
    os.makedirs(data_dir, exist_ok=True)
    fd = os.open(os.path.join(data_dir, LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    got = False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        got = True
    except OSError:
        got = False
    try:
        yield got
    finally:
        if got:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def load_salt(data_dir):
    """Соль для хэшей. Нет файла — создаём (0600). Вызывать под замком."""
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, SALT)
    if not os.path.exists(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (secrets.token_hex(32) + "\n").encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
    try:
        with open(path, "r", encoding="ascii") as f:
            salt = f.read().strip()
    except (OSError, UnicodeDecodeError):
        raise Refusal("соль не читается") from None
    if len(salt) != 64 or any(ch not in "0123456789abcdef" for ch in salt):
        raise Refusal("соль повреждена")
    return salt


def hash_id(salt, value):
    return hashlib.sha256((salt + value).encode("utf-8")).hexdigest()[:16]
