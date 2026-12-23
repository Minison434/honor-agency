"""Состояние data/state.json: атомарная запись и замок. Битый файл не трогаем."""

import contextlib
import fcntl
import json
import os
import tempfile


class StateError(Exception):
    pass


def empty():
    return {"version": 1, "seen": {}, "queue": {}, "alarms": {}, "day": {"date": "", "tasks": {}}, "stale_day": ""}


def load(path):
    """dict или None, если файла нет."""
    try:
        with open(path, encoding="utf-8") as fh:
            st = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise StateError(f"состояние не читается ({type(e).__name__}): {path}. Файл не тронут.")
    ok = (isinstance(st, dict) and st.get("version") == 1
          and isinstance(st.get("seen"), dict)
          and isinstance(st.get("queue"), dict)
          and all(isinstance(q, dict) and all(isinstance(q.get(k), str)
                  for k in ("client", "line", "path", "day")) for q in st["queue"].values())
          and isinstance(st.get("alarms"), dict)
          and all(isinstance(a, dict) and isinstance(a.get("path"), str)
                  and isinstance(a.get("gone_since"), str) and type(a.get("n")) is int
                  for a in st["alarms"].values())
          and isinstance(st.get("day"), dict)
          and isinstance(st["day"].get("date"), str)
          and isinstance(st["day"].get("tasks"), dict)
          and isinstance(st.get("stale_day"), str))
    if not ok:
        raise StateError(f"состояние битое: {path}. Файл не тронут.")
    return st


def save(path, st):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(st, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def lock(path):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, mode=0o700, exist_ok=True)
    with open(path + ".lock", "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StateError("уже идёт другой запуск")
        yield
