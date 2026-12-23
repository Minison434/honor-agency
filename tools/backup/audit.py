#!/usr/bin/env python3
"""Аудит прав: что пользователь агентов может читать, менять и может ли сам поставить «принято».

ТОЛЬКО ЧТЕНИЕ. Ничего не пишет, chmod, sudo, сеть, запуск команд не делает. Отчёт в stdout.

  audit.py [--config FILE] [--root PREFIX] [--user agents]

--root PREFIX — для тестов: все пути (включая /etc/passwd, /etc/group, /etc/wsl.conf,
/etc/sudoers, /etc/sudoers.d) берутся под этим префиксом.

Коды выхода: 0 — проблем нет и всё проверено; 1 — есть проблемы; 2 — есть непроверенное
без проблем или ошибка запуска.
"""
import argparse
import configparser
from collections import Counter
import errno
import json
import os
import posixpath
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import secretscan  # noqa: E402

DEFAULT_KEY_ROOTS = ["/srv/svc", "/srv/agents/honor", "/srv/agents/.paperclip"]
DEFAULT_EXPORT_ROOTS = ["/srv/honor-inbox"]
DEFAULT_USER = "agents"
CONFIG_KEYS = ("key_roots", "export_roots")
MAX_SCAN = 2 * 1024 * 1024
ACL_XATTR = "system.posix_acl_access"
ADMIN_GROUPS = ("sudo", "admin", "wheel", "docker")
SHOW_LIST = 200
SHOW_EXAMPLES = 20
SHOW_ALL_LINES = 50

YES, NO, UNK = "yes", "no", "unk"
UNV_LABEL = secretscan.UNVERIFIED
# папки, внутри которых содержимое не читаем и ключами по образцу не считаем (только права на запись)
CODE_DIRS = frozenset({"node_modules", "venv", ".venv", "__pycache__", ".git"})
# папка-предок, по имени которой все файлы внутри считаются ключами
KEY_FOLDERS = frozenset({"secrets", ".ssh", ".claude", "db", "pgdata"})
KEY_FOLDER_WORDS = ("profile", "session", "cookies", "user-data")


def key_folder(name):
    low = name.lower()
    return low in KEY_FOLDERS or any(w in low for w in KEY_FOLDER_WORDS)


def folder_top(root, parts, pred):
    """Самая верхняя папка внутри root (по частям пути), для которой pred(имя) истинно, или None."""
    for i, name in enumerate(parts):
        if pred(name):
            return posixpath.join(root, *parts[:i + 1])
    return None


class Who:
    def __init__(self, uid, gids):
        self.uid = uid
        self.gids = frozenset(gids)


OTHERS = Who(None, ())


class Audit:
    def __init__(self, prefix, user_name):
        self.prefix = prefix.rstrip("/")
        self.user_name = user_name
        self.user_home = None
        self.user_who = None
        self.user_groups = set()
        self.group_by_name = {}
        self.unv = []
        self.symlinks = 0
        self._enter_cache = {}
        self.recs = []
        self.keys = []
        self.exports = []

    # ---------------------------------------------------------------- базовое

    def real(self, logical):
        return self.prefix + logical

    def add_unv(self, msg):
        if msg not in self.unv:
            self.unv.append(msg)

    def read_text(self, logical, optional=False):
        """Текст файла или None. optional=True: нет файла — не ошибка (None без записи)."""
        try:
            with open(self.real(logical), encoding="utf-8", errors="replace") as f:
                return f.read()
        except FileNotFoundError:
            if not optional:
                self.add_unv(f"НЕ ПРОВЕРЕНО: нет файла {logical}")
            return None
        except OSError as e:
            self.add_unv(f"НЕ ПРОВЕРЕНО: не могу прочитать {logical}: {e.strerror}")
            return None

    def read_bytes_nofollow(self, real):
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError("не обычный файл")
            return f.read(MAX_SCAN + 1)

    # ---------------------------------------------------------------- пользователь

    def load_identity(self):
        text = self.read_text("/etc/passwd")
        group_text = self.read_text("/etc/group")
        if text is None or group_text is None:
            return False
        user = None
        for line in text.splitlines():
            parts = line.split(":")
            if len(parts) >= 6 and parts[0] == self.user_name:
                try:
                    user = (int(parts[2]), int(parts[3]), parts[5])
                except ValueError:
                    user = None
                break
        if user is None:
            self.add_unv(f"НЕ ПРОВЕРЕНО: пользователь {self.user_name} не найден в /etc/passwd")
            return False
        uid, gid, home = user
        self.user_home = home or f"/home/{self.user_name}"
        groups = {}
        for line in group_text.splitlines():
            parts = line.split(":")
            if len(parts) < 3:
                continue
            try:
                ggid = int(parts[2])
            except ValueError:
                continue
            members = [m for m in (parts[3].split(",") if len(parts) > 3 else []) if m]
            groups[parts[0]] = (ggid, members)
        self.group_by_name = {n: g for n, (g, _m) in groups.items()}
        gids = {gid}
        for name, (ggid, members) in groups.items():
            if self.user_name in members or ggid == gid:
                gids.add(ggid)
                self.user_groups.add(name)
        self.user_who = Who(uid, gids)
        return True

    # ---------------------------------------------------------------- права

    def perm_bit(self, st, who, bit):
        if who.uid is not None and st.st_uid == who.uid:
            m = (st.st_mode >> 6) & 7
        elif st.st_gid in who.gids:
            m = (st.st_mode >> 3) & 7
        else:
            m = st.st_mode & 7
        return bool(m & bit)

    def acl(self, real, logical):
        """True — есть ACL, False — нет, None — не смог узнать (тогда это НЕ ПРОВЕРЕНО)."""
        try:
            names = os.listxattr(real, follow_symlinks=True)
        except OSError as e:
            if e.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                return False
            self.add_unv(f"НЕ ПРОВЕРЕНО: не могу прочитать атрибуты (ACL) у {logical}: {e.strerror}")
            return None
        return ACL_XATTR in names

    def _dir_x(self, d, who):
        real = self.real(d)
        try:
            st = os.stat(real)
        except OSError as e:
            self.add_unv(f"НЕ ПРОВЕРЕНО: нет доступа к пути {d}: {e.strerror}")
            return UNK
        if not stat.S_ISDIR(st.st_mode):
            self.add_unv(f"НЕ ПРОВЕРЕНО: {d} не папка")
            return UNK
        acl = self.acl(real, d)
        if acl is None:
            return UNK
        if acl:
            self.add_unv(f"НЕ ПРОВЕРЕНО: есть ACL, по обычным правам не сказать: {d}")
            return UNK
        return YES if self.perm_bit(st, who, 1) else NO

    def enter(self, d, who):
        """Можно ли войти в папку d: право x на d и на всех её предках."""
        key = (d, who.uid, tuple(sorted(who.gids)))
        if key in self._enter_cache:
            return self._enter_cache[key]
        if d == "/":
            res = self._dir_x("/", who)
        else:
            parent = posixpath.dirname(d) or "/"
            pr = self.enter(parent, who)
            res = pr if pr != YES else self._dir_x(d, who)
        self._enter_cache[key] = res
        return res

    def access_file(self, logical, st, who, bit):
        pr = self.enter(posixpath.dirname(logical) or "/", who)
        if pr != YES:
            return pr
        acl = self.acl(self.real(logical), logical)
        if acl is None:
            return UNK
        if acl:
            self.add_unv(f"НЕ ПРОВЕРЕНО: есть ACL, по обычным правам не сказать: {logical}")
            return UNK
        return YES if self.perm_bit(st, who, bit) else NO

    def can_write_entries(self, logical, st, who):
        """Папка: можно ли создавать и удалять в ней записи (x на пути и w на самой папке)."""
        r = self.enter(logical, who)
        if r != YES:
            return r
        return YES if self.perm_bit(st, who, 2) else NO

    # ---------------------------------------------------------------- обход

    def walk(self, root):
        """(путь, lstat, это_папка) для корня и всего дерева. Симлинки не обходятся."""
        real = self.real(root)
        try:
            st = os.lstat(real)
        except OSError as e:
            self.add_unv(f"НЕ ПРОВЕРЕНО: путь не найден или не открывается: {root} ({e.strerror})")
            return []
        if stat.S_ISLNK(st.st_mode):
            self.add_unv(f"НЕ ПРОВЕРЕНО: корень {root} — симлинк, не обхожу")
            return []
        if not stat.S_ISDIR(st.st_mode):
            self.add_unv(f"НЕ ПРОВЕРЕНО: {root} не папка")
            return []
        out = [(root, st, True)]
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                entries = list(os.scandir(self.real(d)))
            except OSError as e:
                self.add_unv(f"НЕ ПРОВЕРЕНО: не могу открыть папку {d}: {e.strerror}")
                continue
            for e in entries:
                lp = posixpath.join(d, e.name)
                try:
                    est = os.lstat(e.path)
                except OSError as ex:
                    self.add_unv(f"НЕ ПРОВЕРЕНО: не могу посмотреть {lp}: {ex.strerror}")
                    continue
                if stat.S_ISLNK(est.st_mode):
                    self.symlinks += 1
                    continue
                is_dir = stat.S_ISDIR(est.st_mode)
                out.append((lp, est, is_dir))
                if is_dir:
                    stack.append(lp)
        return out

    def collect(self, roots, kind):
        recs = []
        for root in roots:
            for lp, st, is_dir in self.walk(root):
                parts = posixpath.relpath(lp, root).split("/")
                anc = parts if is_dir else parts[:-1]
                code_top = folder_top(root, anc, CODE_DIRS.__contains__)
                secret_top = None if code_top else folder_top(root, anc, key_folder)
                recs.append({"path": lp, "st": st, "dir": is_dir, "kind": kind,
                             "name": posixpath.basename(lp),
                             "code_top": code_top, "secret_top": secret_top})
        return recs

    # ---------------------------------------------------------------- анализ

    def analyze(self, key_roots, export_roots):
        self.recs = self.collect(key_roots, "key") + self.collect(export_roots, "export")
        self.code_tops = {r["code_top"] for r in self.recs if r["code_top"]}
        for r in self.recs:
            if r["dir"] or not stat.S_ISREG(r["st"].st_mode):
                continue
            p, st = r["path"], r["st"]
            if r["kind"] == "export":
                r["u"] = self.access_file(p, st, self.user_who, 4)
                r["o"] = self.access_file(p, st, OTHERS, 4)
                r["uw"] = self.access_file(p, st, self.user_who, 2)
                r["ow"] = self.access_file(p, st, OTHERS, 2)
                self.exports.append(r)
                continue
            if r["code_top"]:
                # внутри библиотек и git: содержимое не читаю, только запись для всех
                r["ow"] = self.access_file(p, st, OTHERS, 2)
                continue
            # ключи
            r["u"] = self.access_file(p, st, self.user_who, 4)
            r["o"] = self.access_file(p, st, OTHERS, 4)
            if r["u"] == NO and r["o"] == NO:
                continue
            r["uw"] = self.access_file(p, st, self.user_who, 2)
            r["ow"] = self.access_file(p, st, OTHERS, 2)
            by_name = r["secret_top"] is not None or secretscan.is_secret_name(r["name"])
            labels = []
            if st.st_size > MAX_SCAN:
                if not by_name:
                    self.add_unv(f"НЕ ПРОВЕРЕНО: файл больше 2 МБ, содержимое не смотрел: {p}")
            else:
                try:
                    data = self.read_bytes_nofollow(self.real(p))
                    labels = secretscan.find_secrets(r["name"], data)
                except OSError as e:
                    self.add_unv(f"НЕ ПРОВЕРЕНО: не могу прочитать для поиска ключей {p}: {e.strerror}")
                if UNV_LABEL in labels:
                    self.add_unv(f"НЕ ПРОВЕРЕНО: архив не распаковался, внутри не смотрел: {p}")
                    labels = [x for x in labels if x != UNV_LABEL]
            if by_name or labels:
                r["key"] = True
                r["by_name"] = by_name
                r["labels"] = labels
                self.keys.append(r)

    def key_reason(self, r):
        parts = []
        if r["by_name"]:
            parts.append("секретное имя или папка")
        if r["labels"]:
            parts.append("образец: " + ", ".join(r["labels"]))
        return "; ".join(parts)

    # ---------------------------------------------------------------- проверки для «принято»

    def verdict_checks(self):
        """Список (метка, описание, [сработавшие пути или пояснения], сработало?)."""
        u_keys = [k for k in self.keys if k["u"] == YES]
        checks = []

        hits_a = [k["path"] for k in u_keys
                  if (("paperclip" in k["name"].lower() and secretscan.is_secret_name(k["name"]))
                      or "Paperclip pcp_" in k["labels"])]
        checks.append(("а", "агент читает ключ Paperclip", hits_a))

        hits_b = []
        cfg_path = posixpath.join(self.user_home, ".paperclip/instances/default/config.json")
        text = self.read_text(cfg_path, optional=True)
        if text is None:
            self.add_unv(f"НЕ ПРОВЕРЕНО: нет {cfg_path}, режим Paperclip неизвестен")
        else:
            try:
                mode = json.loads(text).get("server", {}).get("deploymentMode")
            except (ValueError, AttributeError):
                mode = None
                self.add_unv(f"НЕ ПРОВЕРЕНО: {cfg_path} не разбирается как JSON")
            if mode is None:
                self.add_unv(f"НЕ ПРОВЕРЕНО: в {cfg_path} нет server.deploymentMode")
            elif mode == "local_trusted":
                hits_b.append(f"{cfg_path}: server.deploymentMode = local_trusted")
        checks.append(("б", "Paperclip в режиме local_trusted", hits_b))

        hits_c = []
        for k in u_keys:
            parts = k["path"].split("/")
            if ".paperclip" in parts and ("db" in parts or k["path"].endswith("/secrets/master.key")):
                hits_c.append(k["path"])
        checks.append(("в", "агент читает базу Paperclip или master.key", hits_c))

        hits_d = [f"группа {g}" for g in sorted(self.user_groups & set(ADMIN_GROUPS))]
        groups = self.user_groups
        sudo_texts = []
        s_main = self.read_text("/etc/sudoers")
        if s_main is not None:
            sudo_texts.append(("/etc/sudoers", s_main))
        d_real = self.real("/etc/sudoers.d")
        try:
            names = sorted(os.listdir(d_real)) if os.path.isdir(d_real) else []
        except OSError as e:
            names = []
            self.add_unv(f"НЕ ПРОВЕРЕНО: не могу открыть /etc/sudoers.d: {e.strerror}")
        for n in names:
            t = self.read_text(f"/etc/sudoers.d/{n}")
            if t is not None:
                sudo_texts.append((f"/etc/sudoers.d/{n}", t))
        for src, t in sudo_texts:
            for line in t.splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith("User_Alias"):
                    self.add_unv(f"НЕ ПРОВЕРЕНО: в {src} есть User_Alias, разбор не делаю")
                    continue
                if "NOPASSWD" not in s:
                    continue
                subj = s.split()[0]
                if subj == self.user_name or subj == "ALL" or \
                        (subj.startswith("%") and subj[1:] in groups):
                    hits_d.append(f"{src}: {s[:120]}")
        checks.append(("г", "sudo: группа sudo/admin/wheel/docker или NOPASSWD", hits_d))

        hits_e = []
        wsl = self.read_text("/etc/wsl.conf", optional=True)
        if wsl is None:
            hits_e.append("нет /etc/wsl.conf: вероятно, interop включён по умолчанию")
        else:
            cp = configparser.ConfigParser(strict=False, interpolation=None)
            try:
                cp.read_string(wsl)
            except configparser.Error as e:
                self.add_unv(f"НЕ ПРОВЕРЕНО: /etc/wsl.conf не разбирается: {e}")
            else:
                off = cp.has_option("interop", "enabled") and \
                    cp.get("interop", "enabled").strip().lower() == "false"
                if not off:
                    hits_e.append("в /etc/wsl.conf interop не выключен явно")
        checks.append(("д", "interop Windows из WSL не выключен", hits_e))
        return checks

    # ---------------------------------------------------------------- отчёт

    def report(self, key_roots, export_roots, out):
        def p(s=""):
            print(s, file=out)

        p("АУДИТ ПРАВ (только чтение, ничего не меняю)")
        p(f"Пользователь агентов: {self.user_name}")
        if self.user_who is None:
            p("3. Может ли агент сам себе поставить «принято»: НЕ ПРОВЕРЕНО (пользователь не разобран)")
            p()
            p(f"НЕ ПРОВЕРЕНО: {len(self.unv)}")
            for u in self.unv:
                p("   " + u)
            return 0, True
        p(f"Домашняя папка: {self.user_home}")
        p("Группы: " + (", ".join(sorted(self.user_groups)) or "нет"))
        p(f"Папки с ключами: {', '.join(key_roots)}")
        p(f"Папки с выгрузками: {', '.join(export_roots)}")
        p()

        # 1
        readable = [k for k in self.keys if k["u"] == YES]
        plain = [k for k in readable if not k["secret_top"]]
        folded = Counter(k["secret_top"] for k in readable if k["secret_top"])
        p(f"1. Какие ключи может прочитать пользователь агентов: {len(readable)}")
        for k in plain[:SHOW_LIST]:
            p(f"   {k['path']}   ({self.key_reason(k)})")
        if len(plain) > SHOW_LIST:
            p(f"   ... и ещё {len(plain) - SHOW_LIST}")
        for top in sorted(folded):
            p(f"   папка {top}: читает {folded[top]} файлов")
        if not readable:
            p("   нет (по найденным файлам)")
        p()

        # 2
        ex_read = [e for e in self.exports if e["u"] == YES]
        p(f"2. Какие выгрузки может прочитать: файлов {len(ex_read)}")
        for e in ex_read[:SHOW_EXAMPLES]:
            p(f"   {e['path']}")
        if len(ex_read) > SHOW_EXAMPLES:
            p(f"   ... и ещё {len(ex_read) - SHOW_EXAMPLES}")
        changeable_files = [e for e in self.exports if e["uw"] == YES]
        changeable_dirs = [r for r in self.recs if r["kind"] == "export" and r["dir"]
                           and self.can_write_entries(r["path"], r["st"], self.user_who) == YES]
        p(f"   Может изменить или удалить файлов: {len(changeable_files)}, "
          f"создавать и удалять файлы в папках: {len(changeable_dirs)}")
        for e in changeable_files[:SHOW_EXAMPLES]:
            p(f"   изменяемый файл: {e['path']}")
        for r in changeable_dirs[:SHOW_EXAMPLES]:
            p(f"   папка с правом записи: {r['path']}")
        p()

        # 3
        checks = self.verdict_checks()
        hits = [c for c in checks if c[2]]
        if hits:
            verdict = "ДА"
        elif self.unv:
            verdict = "НЕ ПРОВЕРЕНО"
        else:
            verdict = "НЕТ ЯВНЫХ ПУТЕЙ"
        p(f"3. Может ли агент сам себе поставить «принято»: {verdict}")
        for mark, desc, found in checks:
            if found:
                p(f"   ({mark}) ДА — {desc}:")
                for f in found[:SHOW_EXAMPLES]:
                    p(f"       {f}")
            else:
                p(f"   ({mark}) нет — {desc}")
        if verdict == "НЕ ПРОВЕРЕНО":
            p("   Причины непроверенного — см. раздел «НЕ ПРОВЕРЕНО» внизу.")
        p()

        # 4
        all_lines = []
        read_all = Counter()   # папка с ключами -> сколько файлов читают все
        write_all = Counter()  # папка (ключи или библиотеки) -> сколько объектов с записью для всех
        for r in self.recs:
            top = r["code_top"] or r["secret_top"]
            if r["dir"]:
                if self.can_write_entries(r["path"], r["st"], OTHERS) == YES:
                    if top:
                        write_all[top] += 1
                    else:
                        all_lines.append(f"папка с записью для всех: {r['path']}")
                continue
            if not stat.S_ISREG(r["st"].st_mode):
                continue
            if r.get("ow") == YES:
                if top:
                    write_all[top] += 1
                else:
                    all_lines.append(f"файл с записью для всех: {r['path']}")
            if r.get("key") and r.get("o") == YES:
                if r["secret_top"]:
                    read_all[r["secret_top"]] += 1
                else:
                    all_lines.append(f"ключ с чтением для всех: {r['path']}")
            elif r["kind"] == "export" and r.get("o") == YES:
                all_lines.append(f"выгрузка с чтением для всех: {r['path']}")
        read_lines = [f"папка {t}: читает {n} файлов" for t, n in sorted(read_all.items())]
        write_lines = [f"папка {t}: запись для всех: {n} объектов" for t, n in sorted(write_all.items())]
        lines4 = all_lines + read_lines + write_lines
        p(f"4. Что доступно всем: строк {len(lines4)}")
        for line in lines4[:SHOW_ALL_LINES]:
            p("   " + line)
        if len(lines4) > SHOW_ALL_LINES:
            p(f"   ... и ещё {len(lines4) - SHOW_ALL_LINES} (всего {len(lines4)})")
        p()

        # проблемы
        problems = []
        if hits:
            problems.append("агент может сам поставить «принято» (раздел 3)")
        problems += [f"ключ с чтением для всех: {r['path']}" for r in self.keys
                     if r.get("o") == YES and not r["secret_top"]]
        problems += read_lines
        problems += [f"агент может менять ключ: {r['path']}" for r in self.keys
                     if r.get("uw") == YES and not r["secret_top"]]
        changeable_keys = Counter(r["secret_top"] for r in self.keys
                                  if r.get("uw") == YES and r["secret_top"])
        problems += [f"папка {t}: агент может менять {n} файлов" for t, n in sorted(changeable_keys.items())]
        problems += [f"агент может менять выгрузку: {e['path']}" for e in changeable_files]
        ex_all = [e for e in self.exports if e.get("o") == YES]
        if ex_all:
            problems.append(f"выгрузки с чтением для всех: {len(ex_all)} файлов")
        problems += [f"запись для всех: {ln}" for ln in all_lines if ln.startswith(("файл", "папка"))]
        problems += write_lines
        p(f"ПРОБЛЕМЫ: {len(problems)}")
        for pr in problems[:SHOW_ALL_LINES]:
            p("   " + pr)
        if len(problems) > SHOW_ALL_LINES:
            p(f"   ... и ещё {len(problems) - SHOW_ALL_LINES}")
        p()
        tops = sorted(self.code_tops)
        if tops:
            p(f"Не смотрел внутри (код библиотек и git): {len(tops)} папок."
              " Не входит в НЕ ПРОВЕРЕНО и вердикт, только права на запись.")
            for t in tops[:SHOW_ALL_LINES]:
                p("   " + t)
            if len(tops) > SHOW_ALL_LINES:
                p(f"   ... и ещё {len(tops) - SHOW_ALL_LINES}")
            p()
        p(f"НЕ ПРОВЕРЕНО: {len(self.unv)}")
        for u in self.unv[:SHOW_ALL_LINES]:
            p("   " + u)
        if len(self.unv) > SHOW_ALL_LINES:
            p(f"   ... и ещё {len(self.unv) - SHOW_ALL_LINES}")
        if self.symlinks:
            p(f"Симлинки не обходились: {self.symlinks}")
        return len(problems), bool(self.unv)


def load_config(path):
    """Возвращает (key_roots, export_roots, ошибка или None)."""
    if path is None:
        return DEFAULT_KEY_ROOTS, DEFAULT_EXPORT_ROOTS, None
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except OSError as e:
        return DEFAULT_KEY_ROOTS, DEFAULT_EXPORT_ROOTS, f"конфиг не читается: {e.strerror}"
    except ValueError as e:
        return DEFAULT_KEY_ROOTS, DEFAULT_EXPORT_ROOTS, f"конфиг не разбирается как JSON: {e}"
    if not isinstance(obj, dict) or set(obj) - set(CONFIG_KEYS):
        return DEFAULT_KEY_ROOTS, DEFAULT_EXPORT_ROOTS, "конфиг: неизвестные ключи или не объект"
    out = {"key_roots": DEFAULT_KEY_ROOTS, "export_roots": DEFAULT_EXPORT_ROOTS}
    for k in CONFIG_KEYS:
        if k in obj:
            v = obj[k]
            if not isinstance(v, list) or not v or not all(isinstance(x, str) and x.startswith("/") for x in v):
                return DEFAULT_KEY_ROOTS, DEFAULT_EXPORT_ROOTS, f"конфиг: {k} — список абсолютных путей"
            out[k] = v
    return out["key_roots"], out["export_roots"], None


def main(argv=None, out=None):
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description="Аудит прав (только чтение)")
    ap.add_argument("--config")
    ap.add_argument("--root", default="")
    ap.add_argument("--user", default=DEFAULT_USER)
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    key_roots, export_roots, cfg_err = load_config(args.config)
    audit = Audit(args.root, args.user)
    if cfg_err:
        audit.add_unv(f"НЕ ПРОВЕРЕНО: {cfg_err}; взяты настройки по умолчанию")
    if audit.load_identity():
        audit.analyze(key_roots, export_roots)
        problems, unverified = audit.report(key_roots, export_roots, out)
        if problems:
            return 1
        return 2 if unverified else 0
    audit.report(key_roots, export_roots, out)
    return 2


if __name__ == "__main__":
    sys.exit(main())
