#!/usr/bin/env python3
"""Расшифровка новых голосовых из чатов клиентов в текст (faster-whisper, CPU).

Вход:  <inbox>/*/telegram/<chat>/media/<id>_*.{oga,ogg,mp3,m4a}  (mtime за последние N дней)
Выход: <inbox>/_asr/<chat>/<id>.txt  одна строка "[язык длительность_с] текст"
"""
import argparse
import fcntl
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

AUDIO_EXT = (".oga", ".ogg", ".mp3", ".m4a")
WINDOW_DAYS = 14
MAX_FAILURES = 3
MODEL_NAME = "large-v3-turbo"
SAMPLE_RATE = 16000
DEFAULT_INBOX = "/srv/honor-inbox"
DEFAULT_CACHE = os.environ.get("ASR_CACHE") or os.path.expanduser("~/asr/out")
DEFAULT_LOCK = "~/asr/lock"


class DecodeError(Exception):
    pass


class LockBusy(Exception):
    pass


@dataclass(frozen=True)
class Item:
    chat: str
    msg_id: str
    path: str
    mtime: float


@dataclass
class Stats:
    copied: int = 0
    done: int = 0
    failed: int = 0
    skipped_done: int = 0
    skipped_err: int = 0
    limit_hit: bool = False
    ok_ids: list = field(default_factory=list)
    err_ids: list = field(default_factory=list)


def out_path(asr_dir, item):
    return os.path.join(asr_dir, item.chat, item.msg_id + ".txt")


def err_path(asr_dir, item):
    return os.path.join(asr_dir, item.chat, item.msg_id + ".err")


def collect_items(inbox, days, now):
    """Аудио за последние days дней; на один (чат, id) берём самый свежий файл."""
    limit = now - days * 86400
    best = {}
    for top in sorted(os.listdir(inbox)):
        tg = os.path.join(inbox, top, "telegram")
        if not os.path.isdir(tg):
            continue
        for chat in sorted(os.listdir(tg)):
            media = os.path.join(tg, chat, "media")
            if not os.path.isdir(media):
                continue
            for name in os.listdir(media):
                full = os.path.join(media, name)
                if not os.path.isfile(full):
                    continue
                if os.path.splitext(name)[1].lower() not in AUDIO_EXT:
                    continue
                if "_" not in name:
                    continue
                msg_id = name.split("_", 1)[0]
                if not msg_id.isdigit():
                    continue
                mtime = os.stat(full).st_mtime
                if mtime < limit:
                    continue
                key = (chat, msg_id)
                if key not in best or mtime > best[key].mtime:
                    best[key] = Item(chat, msg_id, full, mtime)
    return sorted(best.values(), key=lambda i: (-i.mtime, i.chat, i.msg_id))


def atomic_write(path, data: bytes):
    """Временный файл в той же папке, потом os.replace. Права 644."""
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=d, prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def ensure_chat_dir(asr_dir, chat):
    """Создаёт только папку чата внутри _asr (755). Сам _asr не создаём."""
    d = os.path.join(asr_dir, chat)
    if not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o755)


def read_failures(path):
    if not os.path.isfile(path):
        return 0
    with open(path, "rb") as f:
        return sum(1 for ln in f.read().decode("utf-8", "replace").splitlines() if ln.strip())


def record_error(path, kind):
    """В .err пишем только тип ошибки, одна строка на неудачу."""
    lines = []
    if os.path.isfile(path):
        with open(path, "rb") as f:
            lines = [ln for ln in f.read().decode("utf-8", "replace").splitlines() if ln.strip()]
    lines.append(kind)
    atomic_write(path, ("\n".join(lines) + "\n").encode("utf-8"))


def format_line(lang, seconds, text):
    flat = " ".join(str(text).split())
    return f"[{lang} {seconds:.1f}] {flat}"


def decode_audio(path):
    """ffmpeg -> s16le 16 кГц моно -> float32 [-1, 1]. numpy импортируем здесь."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", path, "-ar", "16000", "-ac", "1", "-f", "s16le", "-"],
            capture_output=True,
        )
    except OSError as e:
        raise DecodeError("ffmpeg") from e
    if proc.returncode != 0:
        raise DecodeError("ffmpeg")
    import numpy as np

    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def make_transcriber():
    """Грузит модель. Вызывать только когда есть что считать."""
    from faster_whisper import WhisperModel

    model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", cpu_threads=6)

    def transcribe(path):
        audio = decode_audio(path)
        seconds = len(audio) / SAMPLE_RATE
        segments, info = model.transcribe(audio, beam_size=5, vad_filter=True)
        text = " ".join(seg.text for seg in segments)
        return format_line(info.language, seconds, text)

    return transcribe


def process(inbox, cache_dir, max_minutes, transcriber_factory, days=WINDOW_DAYS,
            now=None, clock=time.monotonic, log=print):
    asr_dir = os.environ.get("ASR_OUT") or os.path.join(inbox, "_asr")
    start = clock()
    now = time.time() if now is None else now
    st = Stats()
    pending = []

    for it in collect_items(inbox, days, now):
        out = out_path(asr_dir, it)
        if os.path.isfile(out):
            st.skipped_done += 1
            continue
        cached = os.path.join(cache_dir, it.msg_id + ".txt")
        if os.path.isfile(cached):
            with open(cached, "rb") as f:
                data = f.read()
            ensure_chat_dir(asr_dir, it.chat)
            atomic_write(out, data)
            st.copied += 1
            continue
        if read_failures(err_path(asr_dir, it)) >= MAX_FAILURES:
            st.skipped_err += 1
            continue
        pending.append(it)

    transcribe = None
    if pending:
        transcribe = transcriber_factory()  # ошибка загрузки модели — не по файлу, выше

    for it in pending:
        if clock() - start >= max_minutes * 60:
            st.limit_hit = True
            break
        try:
            ensure_chat_dir(asr_dir, it.chat)
            line = transcribe(it.path)
            atomic_write(out_path(asr_dir, it), (line + "\n").encode("utf-8"))
            st.done += 1
            st.ok_ids.append(it.msg_id)
        except Exception as e:
            kind = type(e).__name__
            try:
                record_error(err_path(asr_dir, it), kind)
            except OSError:
                log(f"не записан .err для {it.msg_id}")
            st.failed += 1
            st.err_ids.append((it.msg_id, kind))

    log(f"copied={st.copied} done={st.done} failed={st.failed} "
        f"skipped_done={st.skipped_done} skipped_err={st.skipped_err} "
        f"limit_hit={st.limit_hit} pending={len(pending)}")
    for mid in st.ok_ids:
        log(f"ok {mid}")
    for mid, kind in st.err_ids:
        log(f"err {mid} {kind}")
    return st


@contextmanager
def single_instance(lock_path):
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    fh = open(lock_path, "a+")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockBusy()
        yield
    finally:
        fh.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="ASR голосовых клиентов -> _asr/*.txt")
    ap.add_argument("--inbox", default=DEFAULT_INBOX)
    ap.add_argument("--cache-dir", default=DEFAULT_CACHE)
    ap.add_argument("--lock", default=os.path.expanduser(DEFAULT_LOCK))
    ap.add_argument("--max-minutes", type=float, default=20.0)
    ap.add_argument("--days", type=int, default=WINDOW_DAYS)
    args = ap.parse_args(argv)

    asr_dir = os.environ.get("ASR_OUT") or os.path.join(args.inbox, "_asr")
    if not os.path.isdir(asr_dir):
        print(f"ошибка: нет папки {asr_dir}, создайте её вручную (скрипт её не создаёт)", file=sys.stderr)
        return 2
    try:
        with single_instance(args.lock):
            process(args.inbox, args.cache_dir, args.max_minutes, make_transcriber, days=args.days)
    except LockBusy:
        print("уже идёт другой экземпляр, выход", file=sys.stderr)
        return 0
    except Exception as e:
        print(f"ошибка запуска: {type(e).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
