"""Чтение чатов: messages.jsonl сборщика, вложения и расшифровки.

messages.jsonl: по строке на сообщение, поля id, date, from, text, reply_to, media.
Расшифровки (asr_new.py): <asr_dir>/<имя папки чата>/<id>.txt, строка «[язык длительность] текст».
"""

import hashlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sobytiya.sources import read_file

from .redact import redact

MAX_BYTES = 100 * 1024 * 1024
VOICE_EXT = (".oga", ".ogg")
ASR_LABEL_RE = re.compile(r"^\[[a-z]{2,3} \d+(?:\.\d+)?s?\]\s*")


class ChatError(Exception):
    pass


@dataclass
class Message:
    id: int
    dt: datetime
    author: str
    text: str
    reply_to: object
    media: str
    files: list = field(default_factory=list)
    transcript: str = ""

    @property
    def voice(self):
        names = [f.lower() for f in self.files] + self.media.lower().split()
        return any(n.rstrip("\"'}]),").endswith(VOICE_EXT) for n in names) or "voice" in self.media.lower()

    @property
    def hash(self):
        return hashlib.sha256(self.text.encode("utf-8", "replace")).hexdigest()[:16]


def safe(text):
    """Текст без управляющих и невидимых символов (переводы строк остаются), секреты вырезаны."""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\t", " ")
    text = "".join(c for c in text
                   if c == "\n" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp"))
    return redact(text)


def one_line(text):
    return " ".join(safe(text).split())


def read_transcript(path):
    res = read_file(path)
    if not res:
        return ""
    return ASR_LABEL_RE.sub("", " ".join(res[0]).strip(), count=1).strip()


def _message(obj):
    mid, date = obj["id"], datetime.fromisoformat(obj["date"])
    if type(mid) is not int:
        raise ValueError("id")
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    media = obj.get("media")
    if media and not isinstance(media, str):
        media = json.dumps(media, ensure_ascii=False)
    reply = obj.get("reply_to")
    return Message(mid, date, str(obj.get("from") or "неизвестно"), str(obj.get("text") or ""),
                   reply if type(reply) is int else None, str(media or ""))


def read_chat(folder, asr_dir):
    """Сообщения по возрастанию id или None, если файла нет."""
    path = os.path.join(folder, "messages.jsonl")
    try:
        res = read_file(path, MAX_BYTES)
    except OSError as e:
        raise ChatError(f"не читается ({type(e).__name__}): {path}")
    if res is None:
        return None
    lines = res[0]
    by_id = {}
    for n, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            m = _message(json.loads(line))
        except (ValueError, KeyError, TypeError):
            if n == len(lines) - 1:  # сборщик ещё дописывает последнюю строку
                continue
            raise ChatError(f"битая строка {n + 1}: {path}")
        by_id[m.id] = m  # повтор id: последняя запись вернее
    media_dir = os.path.join(folder, "media")
    try:
        names = os.listdir(media_dir)
    except (FileNotFoundError, NotADirectoryError):
        names = []
    for name in sorted(names):
        head = name.split("_", 1)[0]
        if "_" in name and head.isdigit() and int(head) in by_id:
            by_id[int(head)].files.append(os.path.join(media_dir, name))
    chat = os.path.basename(folder)
    for m in by_id.values():
        if asr_dir:
            try:
                m.transcript = read_transcript(os.path.join(asr_dir, chat, f"{m.id}.txt"))
            except OSError:
                m.transcript = ""
    return [by_id[k] for k in sorted(by_id)]
