"""Журнал действий: одна JSON-строка на событие, append + fsync. Замок data/lock."""

import contextlib
import fcntl
import json
import os
from datetime import timezone

from posting.config import Refusal

FILE = "journal.jsonl"
LOCK = "lock"


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Journal:
    def __init__(self, data_dir, now, after_append=None):
        self.dir = data_dir
        self.path = os.path.join(data_dir, FILE)
        self.now = now
        self.after_append = after_append

    def records(self):
        """Все записи. Битая строка (в том числе последняя без перевода строки) — Refusal."""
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
            if not isinstance(obj, dict) or not isinstance(obj.get("event"), str):
                raise Refusal("журнал повреждён: строка {} не событие".format(n))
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
        if self.after_append is not None:
            self.after_append(rec)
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
