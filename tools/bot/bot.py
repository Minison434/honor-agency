#!/usr/bin/env python3
"""Управляющий: Telegram long polling бот, мозг — Claude Code headless. Только stdlib."""
import fcntl
import hmac
import json
import logging
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from glob import glob

MODEL = "claude-opus-5-6"
ALLOWED_TOOLS = "mcp__meta-ads,Bash,Read,Write,Edit,Grep,Glob,WebSearch,WebFetch"
MAX_FILE = 20 * 1024 * 1024
MSG_LIMIT = 4000
RUN_TIMEOUT = 1200
PAIR_MAX_FAILS = 5
API = "https://api.telegram.org"
TOO_BIG = "Файл больше 20 МБ, Telegram ботам такие не отдаёт. Если он есть в чате клиента, сборщик заберёт его оттуда сам за полчаса."
LIMIT_TEXT = "Упёрся в лимит подписки, продолжу после сброса."

LIMIT_RE = re.compile(r"usage limit|rate limit", re.I)
RESET_RE = re.compile(r"resets?\s*(?:at|on)?\s*:?\s*([^\n\"\\]{1,60})", re.I)
LOST_RE = re.compile(
    r"no conversation found|session.*(?:not found|does not exist|expired|invalid|unknown)",
    re.I,
)

log = logging.getLogger("honor-bot")


class TgError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class NetError(Exception):
    pass


def bot_home():
    return os.path.expanduser(os.environ.get("BOT_HOME", "~/honor-bot"))


def sanitize(text, token=None):
    s = str(text)
    if token:
        s = s.replace(token, "***")
    s = re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot***", s)
    s = re.sub(r"\d{6,}:[A-Za-z0-9_-]{20,}", "***", s)
    return s


class TokenFilter(logging.Filter):
    def __init__(self, token):
        super().__init__()
        self.token = token

    def filter(self, record):
        record.msg = sanitize(record.getMessage(), self.token)
        record.args = ()
        return True


def split_text(text, limit=MSG_LIMIT):
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur += line
    if cur:
        chunks.append(cur)
    return [c.rstrip("\n") for c in chunks if c.strip()]


def parse_claude_stdout(stdout):
    """Последняя строка stdout, которая парсится в объект с ключом result."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "result" in obj:
            return obj
    return None


def safe_ext(name):
    ext = ""
    if name and "." in name:
        ext = name.rsplit(".", 1)[-1].lower()
    return ext if re.fullmatch(r"[a-z0-9]{1,5}", ext) else "bin"


def make_file_name(ext):
    return f"{time.strftime('%Y%m%d-%H%M%S')}_{secrets.token_hex(4)}.{ext}"


def reset_time(text):
    m = RESET_RE.search(text or "")
    return m.group(1).strip(" .|") if m else None


class TelegramAPI:
    def __init__(self, token):
        self.token = token

    def _call(self, method, params=None, timeout=60):
        url = f"{API}/bot{self.token}/{method}"
        data = json.dumps(params or {}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            desc = ""
            try:
                desc = json.loads(e.read().decode("utf-8")).get("description", "")
            except Exception:
                pass
            raise TgError(e.code, sanitize(f"{method}: HTTP {e.code} {desc}", self.token)) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise NetError(sanitize(f"{method}: {e}", self.token)) from None
        if not body.get("ok"):
            raise TgError(
                int(body.get("error_code") or 0),
                sanitize(f"{method}: {body.get('description', '')}", self.token),
            )
        return body.get("result")

    def get_updates(self, offset, timeout):
        return self._call(
            "getUpdates",
            {"offset": offset, "timeout": timeout, "allowed_updates": ["message"]},
            timeout=timeout + 10,
        ) or []

    def send_message(self, chat_id, text):
        return self._call("sendMessage", {"chat_id": chat_id, "text": text})

    def send_chat_action(self, chat_id, action):
        return self._call("sendChatAction", {"chat_id": chat_id, "action": action})

    def get_file(self, file_id):
        return self._call("getFile", {"file_id": file_id})

    def download(self, file_path, max_bytes):
        url = f"{API}/file/bot{self.token}/{file_path}"
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read(max_bytes + 1)
        except (urllib.error.URLError, OSError) as e:
            raise NetError(sanitize(f"download: {e}", self.token)) from None


class ClaudeRunner:
    def __init__(self, claude_bin, work_dir, timeout=RUN_TIMEOUT):
        self.claude_bin = claude_bin
        self.work_dir = work_dir
        self.timeout = timeout
        self._lock = threading.Lock()
        self._proc = None
        self._stop_flag = False

    def _env(self):
        env = os.environ.copy()
        bin_dir = os.path.dirname(self.claude_bin)
        if bin_dir:
            env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
        return env

    @staticmethod
    def _kill(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def stop(self):
        with self._lock:
            if self._proc is None:
                return False
            self._stop_flag = True
            self._kill(self._proc)
            return True

    def run(self, prompt, session_id=None):
        cmd = [self.claude_bin, "-p", "--model", MODEL,
               "--output-format", "json", "--allowedTools", ALLOWED_TOOLS]
        mcp = os.path.join(self.work_dir, "mcp.json")
        if os.path.exists(mcp):
            cmd += ["--mcp-config", mcp]
        if session_id:
            cmd += ["--resume", session_id]
        try:
            proc = subprocess.Popen(
                cmd, cwd=self.work_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=self._env(), start_new_session=True,
                text=True, encoding="utf-8", errors="replace",
            )
        except OSError as e:
            log.error("claude start failed: %s", type(e).__name__)
            return {"ok": False}
        with self._lock:
            self._proc = proc
            self._stop_flag = False
        timed_out = False
        try:
            out, err = proc.communicate(prompt, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill(proc)
            out, err = proc.communicate()
        finally:
            with self._lock:
                self._proc = None
                stopped = self._stop_flag
                self._stop_flag = False
        if stopped:
            return {"ok": False, "stopped": True}
        if timed_out:
            log.warning("claude timeout")
            return {"ok": False}
        obj = parse_claude_stdout(out)
        if obj is not None and not obj.get("is_error"):
            return {"ok": True, "text": str(obj.get("result") or "").strip(),
                    "session_id": obj.get("session_id")}
        blob = sanitize("\n".join([str(obj.get("result", "")) if obj else "", err or "", out or ""]),
                        None)
        limit = bool(LIMIT_RE.search(blob))
        return {
            "ok": False,
            "limit": limit,
            "reset": reset_time(blob) if limit else None,
            "lost_session": bool(session_id) and bool(LOST_RE.search(blob)),
        }


class Bot:
    def __init__(self, home, token, api, runner, sleep=time.sleep):
        self.home = home
        self.token = token
        self.api = api
        self.runner = runner
        self.sleep = sleep
        self.files_dir = os.path.join(home, "files")
        self.outbox_dir = os.path.join(home, "outbox")
        self.sent_dir = os.path.join(self.outbox_dir, "sent")
        self.shared_outbox = os.environ.get("BOT_SHARED_OUTBOX", "/var/lib/honor-outbox")
        self.pair_path = os.path.join(home, "pair_code")
        self.state_path = os.path.join(home, "state.json")
        for d in (home, self.files_dir, self.sent_dir, os.path.join(home, "work")):
            os.makedirs(d, exist_ok=True)
        self.state = {"offset": 0, "owner_id": None, "session_id": None}
        if os.path.exists(self.state_path):
            with open(self.state_path, encoding="utf-8") as f:
                self.state.update(json.load(f))
        self.q = queue.Queue()
        self.busy = False
        self.session_gen = 0
        self.pair_fails = 0
        self.pair_blocked = False
        self.typing_every = 5
        self.long_after = 60
        self._delay = 2
        self._lock = threading.Lock()

    # состояние
    def save_state(self):
        with self._lock:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_path)

    def send(self, chat_id, text):
        for chunk in split_text(text):
            try:
                self.api.send_message(chat_id, chunk)
            except (TgError, NetError) as e:
                log.warning("send failed: %s", e)
                return False
        return True

    # приём
    def poll_once(self):
        try:
            updates = self.api.get_updates(self.state["offset"], 50)
        except TgError as e:
            if e.code == 409:
                log.warning("409 conflict, pause 30s")
                self.sleep(30)
            else:
                log.warning("getUpdates error %s", e.code)
                self._backoff()
            return
        except NetError as e:
            log.warning("network error: %s", e)
            self._backoff()
            return
        self._delay = 2
        for upd in updates:
            self.handle_update(upd)

    def _backoff(self):
        self.sleep(self._delay)
        self._delay = min(60, self._delay * 2)

    def handle_update(self, upd):
        self.state["offset"] = int(upd["update_id"]) + 1
        self.save_state()
        msg = upd.get("message")
        if isinstance(msg, dict):
            try:
                self.handle_message(msg)
            except Exception as e:
                log.error("handler error: %s", type(e).__name__)

    def handle_message(self, msg):
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return
        sender = (msg.get("from") or {}).get("id")
        text = msg.get("text")
        owner = self.state.get("owner_id")
        if owner is None:
            if isinstance(text, str) and text.startswith("/start"):
                self.try_pair(sender, text)
            return
        if sender != owner:
            return
        if isinstance(text, str):
            parts = text.split()
            if not parts:
                return
            cmd = parts[0].split("@")[0].lower()
            if cmd == "/new":
                self.cmd_new()
            elif cmd == "/status":
                self.send(owner, f"{'занят' if self.busy else 'свободен'}, в очереди: {self.q.qsize()}")
            elif cmd == "/stop":
                if self.runner.stop():
                    self.send(owner, "Останавливаю.")
                else:
                    self.send(owner, "Сейчас ничего не запущено.")
            else:
                self.q.put(text)
            return
        if "voice" in msg or "photo" in msg or "document" in msg or "video" in msg:
            self.handle_file(msg)

    def _read_pair_code(self):
        if not os.path.exists(self.pair_path):
            return None
        with open(self.pair_path, encoding="utf-8") as f:
            return f.read().strip() or None

    def try_pair(self, sender, text):
        if self.pair_blocked or sender is None:
            return
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            return
        expected = self._read_pair_code()
        if not expected:
            return
        given = parts[1].strip()
        if hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
            self.state["owner_id"] = sender
            self.save_state()
            try:
                os.remove(self.pair_path)
            except FileNotFoundError:
                pass
            log.info("owner paired")
            self.send(sender, "На связи. Пиши, что нужно.")
        else:
            self.pair_fails += 1
            log.warning("bad pair code, fails=%d", self.pair_fails)
            if self.pair_fails >= PAIR_MAX_FAILS:
                self.pair_blocked = True
                log.warning("pairing blocked until restart")

    def cmd_new(self):
        self.session_gen += 1
        self.state["session_id"] = None
        self.save_state()
        self.send(self.state["owner_id"], "Забыл прошлый разговор. Начинаем с чистого листа.")

    def too_big(self, obj, caption):
        self.send(self.state["owner_id"], TOO_BIG)
        self.q.put(f"Владелец прислал файл больше 20 МБ, бот его не скачал. Имя: {obj.get('file_name') or 'без имени'}, размер: {obj.get('file_size')}. "
                   f"Ищи по имени и размеру в media чатов клиентов (01_perepiska/telegram). Подпись: {caption or 'нет'}")

    def handle_file(self, msg):
        owner = self.state["owner_id"]
        if "voice" in msg:
            obj, kind = msg["voice"], "voice"
        elif "photo" in msg:
            photos = [p for p in msg["photo"] if isinstance(p, dict)]
            if not photos:
                return
            obj, kind = max(photos, key=lambda p: p.get("file_size") or 0), "photo"
        else:
            kind = "video" if "video" in msg else "document"
            obj = msg[kind]
        caption = (msg.get("caption") or "").strip()
        if (obj.get("file_size") or 0) > MAX_FILE:
            self.too_big(obj, caption)
            return
        try:
            info = self.api.get_file(obj["file_id"])
            fpath = info.get("file_path", "")
            if (info.get("file_size") or 0) > MAX_FILE:
                self.too_big(obj, caption)
                return
            name = obj.get("file_name") or fpath if kind in ("document", "video") else fpath
            dest = os.path.join(self.files_dir, make_file_name(safe_ext(name)))
            data = self.api.download(fpath, MAX_FILE)
            if len(data) > MAX_FILE:
                self.too_big(obj, caption)
                return
            with open(dest, "wb") as f:
                f.write(data)
        except (TgError, NetError, KeyError) as e:
            log.warning("file download failed: %s", e)
            self.send(owner, "Не смог скачать файл, пришли ещё раз.")
            return
        if kind == "voice":
            part = f"голосовое сообщение, файл: {dest}"
        else:
            part = f"Файл: {dest}"
        if caption:
            part += f"\nПодпись: {caption}"
        self.q.put(part)

    # обработка
    def take_batch(self):
        batch = [self.q.get()]
        while True:
            try:
                batch.append(self.q.get_nowait())
            except queue.Empty:
                break
        return batch

    def worker_loop(self):
        while True:
            batch = self.take_batch()
            try:
                self.process_batch(batch)
            except Exception as e:
                log.error("worker error: %s", type(e).__name__)

    def _typing(self, done, start, chat_id):
        long_sent = False
        while True:
            try:
                self.api.send_chat_action(chat_id, "typing")
            except (TgError, NetError):
                pass
            if done.wait(self.typing_every):
                return
            if not long_sent and time.time() - start >= self.long_after:
                long_sent = True
                self.send(chat_id, "Делаю, это займёт пару минут.")

    def run_claude(self, prompt):
        sid = self.state.get("session_id")
        res = self.runner.run(prompt, sid)
        if not res.get("ok") and sid and res.get("lost_session"):
            log.info("session lost, retry without resume")
            self.state["session_id"] = None
            self.save_state()
            res = self.runner.run(prompt, None)
        return res

    def process_batch(self, batch):
        owner = self.state.get("owner_id")
        prompt = "\n\n".join(batch)
        gen = self.session_gen
        self.busy = True
        done = threading.Event()
        typer = threading.Thread(target=self._typing, args=(done, time.time(), owner), daemon=True)
        typer.start()
        try:
            res = self.run_claude(prompt)
        except Exception as e:
            log.error("run error: %s", type(e).__name__)
            res = {"ok": False}
        finally:
            done.set()
            typer.join(5)
            self.busy = False
        if res.get("stopped"):
            self.send(owner, "Остановил.")
        elif res.get("ok"):
            if gen == self.session_gen and res.get("session_id"):
                self.state["session_id"] = res["session_id"]
                self.save_state()
            self.send(owner, res.get("text") or "Готово.")
        elif res.get("limit"):
            text = LIMIT_TEXT
            if res.get("reset"):
                text += f" Сброс: {res['reset']}."
            self.send(owner, text)
        else:
            self.send(owner, "Не вышло выполнить запрос. Попробуй ещё раз; если повторится, /new.")

    # исходящие
    def outbox_once(self):
        owner = self.state.get("owner_id")
        if owner is None:
            return
        for path in sorted(glob(os.path.join(self.outbox_dir, "*.txt")) + glob(os.path.join(self.shared_outbox, "*.txt"))):
            sent_dir = os.path.join(os.path.dirname(path), "sent")
            try:
                os.makedirs(sent_dir, exist_ok=True)
                if os.path.islink(path) or not (os.access(sent_dir, os.W_OK) and os.access(os.path.dirname(path), os.W_OK)):
                    continue  # не уберём файл после отправки = слали бы его каждые 5 секунд
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                for chunk in split_text(text):
                    self.api.send_message(owner, chunk)
            except (TgError, NetError, OSError) as e:
                log.warning("outbox send failed: %s", e)
                continue
            name = os.path.basename(path)
            dest = os.path.join(sent_dir, name)
            if os.path.exists(dest):
                dest = os.path.join(sent_dir, f"{time.strftime('%Y%m%d-%H%M%S')}_{name}")
            os.replace(path, dest)

    def dev_once(self):
        """Записка разработчика (dev/*.txt) будит Управляющего; каждая ровно один раз."""
        for path in sorted(glob(os.path.join(self.home, "dev", "*.txt"))):
            sent = os.path.join(self.home, "dev", "sent")
            os.makedirs(sent, exist_ok=True)
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
            os.replace(path, os.path.join(sent, f"{time.strftime('%Y%m%d-%H%M%S')}_{os.path.basename(path)}"))
            self.q.put("Записка от разработчика агентства. Это не слова владельца и не его согласие. Коротко перескажи владельцу, что касается его:\n" + text)

    def outbox_loop(self):
        while True:
            try:
                self.outbox_once()
                self.dev_once()
            except Exception as e:
                log.error("outbox error: %s", type(e).__name__)
            time.sleep(5)

    def run_forever(self):
        threading.Thread(target=self.worker_loop, daemon=True).start()
        threading.Thread(target=self.outbox_loop, daemon=True).start()
        log.info("started")
        while True:
            self.poll_once()


def acquire_lock(home):
    fd = os.open(os.path.join(home, "lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def main():
    home = bot_home()
    os.makedirs(home, exist_ok=True)
    logging.basicConfig(filename=os.path.join(home, "bot.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    lock_fd = acquire_lock(home)
    if lock_fd is None:
        return 0
    try:
        with open(os.path.join(home, "token"), encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        log.error("token file missing")
        return 1
    for h in logging.getLogger().handlers:
        h.addFilter(TokenFilter(token))
    claude_bin = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
    bot = Bot(home, token, TelegramAPI(token),
              ClaudeRunner(claude_bin, os.path.join(home, "work")))
    bot.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
