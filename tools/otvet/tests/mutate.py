"""Мутационная проверка защит: каждая мутация должна ломать хотя бы один тест.

Для каждой мутации: свежая копия проекта в TMPDIR, old должен встречаться в файле
ровно один раз, замена, потом unittest discover (последовательно, nice).
Ожидаем провал тестов. Если тесты прошли — мутация выжила: печатаем и выходим с 1.
Запуск из корня проекта: python3 tests/mutate.py [A:B] — только мутации с индексами A..B-1
(полный прогон долгий: режьте на куски, каждый кусок укладывайте в timeout).
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ITEMS = ("otvet", "tests", "config.example.json", "rules.json", "texts")

MUTATIONS = [
    ("live=false не шлёт POST", "otvet/engine.py",
     '    if not cfg.live:\n        print("было бы отправлено',
     '    if False:\n        print("было бы отправлено'),
    ("STOP до запуска (шаг 2)", "otvet/engine.py",
     "def _body(r):\n    cfg = r.cfg\n    _check_stop(r)",
     "def _body(r):\n    cfg = r.cfg\n    pass"),
    ("STOP в data/ учитывается", "otvet/engine.py",
     "            or os.path.exists(_path(cfg, STOP_FILE)))",
     "            or False)"),
    ("STOP перед POST", "otvet/engine.py",
     "def _send(r, g, rule, msg, ph, mh):\n    _check_stop(r)",
     "def _send(r, g, rule, msg, ph, mh):\n    pass"),
    ("test_only фильтр", "otvet/engine.py",
     "    if cfg.test_only and msg.igsid not in cfg.test_only:\n        return False",
     "    if False:\n        return False"),
    ("момент включения: старые не отвечаем", "otvet/engine.py",
     "if live and not m.t > enable_t:",
     "if False:"),
    ("возраст 23 ч при выборе", "otvet/engine.py",
     "        if now - m.t > WINDOW:",
     "        if False:"),
    ("возраст 23 ч при повторной проверке", "otvet/engine.py",
     "    if now - trig.t > WINDOW:",
     "    if False:"),
    ("24 ч на человека+правило", "otvet/engine.py",
     'if a["person"] == ph and a["rule"] == rule_id and now - a["t"] < DAY:',
     'if a["rule"] == rule_id and now - a["t"] < DAY:'),
    ("24 ч на правило: окно не проверяется", "otvet/engine.py",
     'if a["person"] == ph and a["rule"] == rule_id and now - a["t"] < DAY:',
     'if a["person"] == ph and a["rule"] == rule_id and False:'),
    ("лимит в час", "otvet/engine.py",
     "return hour < cfg.max_per_hour and day < cfg.max_per_day",
     "return True and day < cfg.max_per_day"),
    ("лимит в сутки", "otvet/engine.py",
     "return hour < cfg.max_per_hour and day < cfg.max_per_day",
     "return hour < cfg.max_per_hour and True"),
    ("mid уже есть intent", "otvet/engine.py",
     "    if mh in active:\n        return False",
     "    if False:\n        return False"),
    ("наше исходящее новее (шаг 6)", "otvet/engine.py",
     "if last_out is not None and not m.t > last_out:",
     "if False:"),
    ("новее неклассифицированный блокирует (шаг 6)", "otvet/engine.py",
     "        if seen_unclassified:\n            return None",
     "        if False:\n            return None"),
    ("шаг 7: входящее новее не проверяется", "otvet/engine.py",
     "        if not m.ours and m.t > trig.t:",
     "        if False:"),
    ("шаг 7: наше новее не проверяется", "otvet/engine.py",
     "        if m.ours and m.t > trig.t:",
     "        if False:"),
    ("выключенное правило не отвечает", "otvet/match.py",
     "    if not rule.enabled:\n        return None",
     "    if False:\n        return None"),
    ("стоп-слова", "otvet/match.py",
     "    if any(t in rules.skip for t in toks):",
     "    if False:"),
    ("max_words", "otvet/match.py",
     "if len(toks) <= r.max_words and any(",
     "if any("),
    ("ambiguous не переотправляется (unknown)", "otvet/engine.py",
     'r.journal.append({"event": "unknown", "mid": mh})',
     'r.journal.append({"event": "rate", "mid": mh})'),
    ("intent пишется до POST", "otvet/engine.py",
     '    r.journal.append({"event": "intent", "person": ph, "mid": mh, "rule": rule.id})',
     "    pass"),
    ("замок занят — тихий выход", "otvet/engine.py",
     "        if not got:\n            return 0\n        r = Run(",
     "        if False:\n            return 0\n        r = Run("),
    ("файл denied блокирует", "otvet/engine.py",
     "    if os.path.exists(_path(cfg, DENIED_FILE)):",
     "    if False:"),
    ("окно 24ч (2534022) не denied", "otvet/graph.py",
     "    if code == 10 and sub in WINDOW_SUBCODES:",
     "    if False:"),
    ("пауза pause_until не проверяется", "otvet/engine.py",
     "    if pause is not None and pause > r.now():",
     "    if False:"),
    ("лимит 1000 байт", "otvet/match.py",
     "            if nbytes > TEXT_LIMIT:",
     "            if False:"),
    ("forget не даёт guide", "otvet/engine.py",
     "    if forgets and msg.t < max(forgets):",
     "    if False:"),
    ("в журнал утекает сырой mid", "otvet/engine.py",
     'r.journal.append({"event": "sent", "mid": mh})',
     'r.journal.append({"event": "sent", "mid": mh, "raw": msg.mid})'),
    ("ok без message_id не sent", "otvet/engine.py",
     "        if not isinstance(mid_out, str) or not mid_out:",
     "        if False:"),
    ("коды denied без 10", "otvet/graph.py",
     "DENIED_CODES = {10, 200, 3}",
     "DENIED_CODES = {200, 3}"),
    ("613 больше не rate", "otvet/graph.py",
     "RATE_CODES = {4, 17, 32, 613, 80001, 80002}",
     "RATE_CODES = {4, 17, 32, 80001, 80002}"),
    ("редиректы разрешены", "otvet/graph.py",
     "    def redirect_request(self, req, fp, code, msg, headers, newurl):\n        return None",
     "    def redirect_request(self, req, fp, code, msg, headers, newurl):\n"
     "        return urllib.request.HTTPRedirectHandler.redirect_request(\n"
     "            self, req, fp, code, msg, headers, newurl)"),
    ("GET: любые пути разрешены", "otvet/graph.py",
     "        return CONV_ID_RE.match(path) is not None",
     "        return True"),
    ("пагинация больше 5 страниц", "otvet/graph.py",
     "        for _ in range(MAX_PAGES):",
     "        for _ in range(MAX_PAGES + 2):"),
    ("токен в URL GET", "otvet/graph.py",
     '            url += "?" + urllib.parse.urlencode(params)',
     '            url += "?" + urllib.parse.urlencode(dict(params, access_token=self._token))'),
    ("права токена не проверяются", "otvet/graph.py",
     "    if st.st_mode & 0o077:",
     "    if False:"),
    ("config: тип live не проверяется", "otvet/config.py",
     '    if not isinstance(obj["live"], bool):',
     "    if False:"),
    ("config: нет ключей не проверяются", "otvet/config.py",
     "    if missing:\n        raise Refusal",
     "    if False:\n        raise Refusal"),
    ("config: дубль ключа не отказ", "otvet/config.py",
     "        if key in out:",
     "        if False:"),
    ("журнал: битая строка не отказ", "otvet/journal.py",
     'raise Refusal("журнал повреждён: строка {} не разбирается".format(n)) from None',
     "continue"),
    ("журнал: незаконченная строка не отказ", "otvet/journal.py",
     'if data and not data.endswith(b"\\n"):',
     "if False:"),
    ("журнал 0600 не соблюдается", "otvet/journal.py",
     "os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)",
     "os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)"),
    # ---- zhdut: только чтение, ожидание ответа, гайд, маскировка, выход ----
    ("zhdut: не-GET запрещён", "otvet/zhdut.py",
     '        if req.get_method() != "GET":',
     "        if False:"),
    ("zhdut: post бросает", "otvet/zhdut.py",
     '    def post(self, path, body):\n        raise RuntimeError("zhdut: POST запрещён")',
     "    def post(self, path, body):\n        return None"),
    ("zhdut: аккаунт по username", "otvet/zhdut.py",
     '            or ig.get("username") != cfg.ig_username):',
     "            ):"),
    ("zhdut: аккаунт по id", "otvet/zhdut.py",
     '    if (not isinstance(ig, dict) or ig.get("id") != cfg.ig_user_id',
     "    if (not isinstance(ig, dict)"),
    ("zhdut: остановка пагинации по 7 дням", "otvet/zhdut.py",
     "        if data and all(_is_old(c, limit) for c in data):\n            break",
     "        if False:\n            break"),
    ("zhdut: лимит 200 страниц", "otvet/zhdut.py",
     "        if pages >= MAX_PAGES:",
     "        if pages >= MAX_PAGES + 1000:"),
    ("zhdut: ошибка 100 не откатывает поля", "otvet/zhdut.py",
     '            if e.code == 100 and level < len(CONV_FIELDS) - 1:',
     "            if False:"),
    ("zhdut: ошибка страницы не валит прогон", "otvet/zhdut.py",
     "            raise\n        pages += 1",
     "            return out\n        pages += 1"),
    ("zhdut: горячий без порядка analiz", "otvet/zhdut.py",
     "            if an_times and min(an_times) < last_out:",
     "            if an_times:"),
    ("zhdut: горячий без проверки не-бареных", "otvet/zhdut.py",
     "                hot = any(not _is_bare(m.text, rules) for m in newer)",
     "                hot = True"),
    ("zhdut: ответили — всё равно ждём", "otvet/zhdut.py",
     "        if not newer:\n            continue",
     "        if False:\n            pass"),
    ("zhdut: окно 7 дней не проверяется", "otvet/zhdut.py",
     "        if now - newest.t > WINDOW:\n            continue",
     "        if False:\n            continue"),
    ("zhdut: горячие не наверх", "otvet/zhdut.py",
     '    return (0 if w["hot"] else 1, 1 if w["expired"] else 0, w["left_minutes"])',
     '    return (1, 1 if w["expired"] else 0, w["left_minutes"])'),
    ("zhdut: просроченные не в конце", "otvet/zhdut.py",
     '    return (0 if w["hot"] else 1, 1 if w["expired"] else 0, w["left_minutes"])',
     '    return (0 if w["hot"] else 1, 0, w["left_minutes"])'),
    ("zhdut: СРОЧНО не ставится", "otvet/zhdut.py",
     '            "urgent": (not expired) and left < URGENT,',
     '            "urgent": False,'),
    ("zhdut: срочное повторяется каждый раз", "otvet/zhdut.py",
     '    elif w["urgent"] and not prev.get("urgent"):',
     '    elif w["urgent"]:'),
    ("zhdut: новое mid не печатается", "otvet/zhdut.py",
     '            if prev is None or prev.get("mid") != w["mh"]:',
     "            if prev is not None and False:"),
    ("zhdut: гайд печатается повторно", "otvet/zhdut.py",
     "            if ph not in guide:",
     "            if True:"),
    ("zhdut: забытый не в гайде (сообщения старее забвения)", "otvet/zhdut.py",
     "            if fg is not None and m.t <= fg:\n                continue",
     "            if False:\n                continue"),
    ("zhdut: забытый не в ожидании", "otvet/zhdut.py",
     "        if fg is not None and newest.t <= fg:\n            continue",
     "        if False:\n            continue"),
    ("zhdut: delete-person не чистит out-json", "otvet/zhdut.py",
     "    _drop_from_out(cfg.data_dir, disp)",
     "    pass"),
    ("zhdut: delete-person не чистит гайд", "otvet/zhdut.py",
     '        gent = state["guide"].pop(ph, None)',
     '        gent = state["guide"].get(ph, None)'),
    ("zhdut: почта не маскируется", "otvet/zhdut.py",
     '    text = _EMAIL_RE.sub("[почта]", text)',
     "    pass"),
    ("zhdut: телефон не маскируется", "otvet/zhdut.py",
     "    return _PHONE_RE.sub(phone, text)",
     "    return text"),
    ("zhdut: превью длиннее 80", "otvet/zhdut.py",
     "    return body[:PREVIEW_LEN]",
     "    return body[:PREVIEW_LEN + 1]"),
    ("zhdut: переводы строк не заменяются", "otvet/zhdut.py",
     '    body = _NEWLINE_RE.sub(" ", mask(text))',
     "    body = mask(text)"),
    ("zhdut: вложение без слова", "otvet/zhdut.py",
     "    if not text.strip():\n        return _attach_word(raw)",
     "    if False:\n        return _attach_word(raw)"),
    ("zhdut: стикер = фото", "otvet/zhdut.py",
     '            return "стикер"',
     '            return "фото"'),
    ("zhdut: state не 0600", "otvet/zhdut.py",
     "        os.fchmod(fd, mode)",
     "        os.fchmod(fd, 0o644)"),
    ("zhdut: outbox не 0640", "otvet/zhdut.py",
     "        os.fchmod(fd, 0o640)",
     "        os.fchmod(fd, 0o644)"),
    ("zhdut: state сохраняется до вывода", "otvet/zhdut.py",
     "        try:\n            _atomic_write(os.path.join(cfg.data_dir, OUT_FILE), out_bytes)",
     "        _save_state(cfg.data_dir, dict(state, shown=new_shown, guide=guide, names=names))\n"
     "        try:\n            _atomic_write(os.path.join(cfg.data_dir, OUT_FILE), out_bytes)"),
    ("zhdut: текст в state", "otvet/zhdut.py",
     '        state["unparsed_shown"] = unparsed',
     '        state["unparsed_shown"] = unparsed\n        state["last_text"] = text'),
    ("zhdut: занят замок — не выходим", "otvet/zhdut.py",
     "        if not got:\n            return None",
     "        if False:\n            return None"),
    ("zhdut: ошибка → код 0", "otvet/zhdut.py",
     "        _fail(cfg_path, _reason(e), outbox, now)\n        return 2",
     "        _fail(cfg_path, _reason(e), outbox, now)\n        return 0"),
    ("zhdut: пусто → непустой вывод", "otvet/zhdut.py",
     r'    text = "\n".join(lines) + "\n" if lines else ""',
     r'    text = "\n".join(lines) + "\n" if True else ""'),
    ("zhdut: пауза не проверяется", "otvet/zhdut.py",
     "        if pause is not None and pause > now():",
     "        if False:"),
    ("zhdut: часовой пояс не Киев", "otvet/zhdut.py",
     'KYIV = ZoneInfo("Europe/Kyiv")',
     "KYIV = timezone.utc"),
    ("zhdut: строка «не разобрано» повторяется", "otvet/zhdut.py",
     '    if new_items or new_guide or (unparsed > 0 and unparsed != state["unparsed_shown"]):',
     "    if new_items or new_guide or (unparsed > 0):"),
    ("zhdut: ошибка в outbox повторяется", "otvet/zhdut.py",
     '    state["last_error"] = None',
     "    pass"),
]


def copy_project(dst):
    os.makedirs(dst)
    for item in ITEMS:
        src = os.path.join(ROOT, item)
        target = os.path.join(dst, item)
        if os.path.isdir(src):
            shutil.copytree(src, target, ignore=shutil.ignore_patterns("__pycache__", "data"))
        else:
            shutil.copy(src, target)


def run_suite(cwd):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run(["nice", "-n", "15", sys.executable, "-m", "unittest",
                        "discover", "-s", "tests"],
                       cwd=cwd, env=env, capture_output=True, text=True, timeout=600)
    return r.returncode


def main(argv=()):
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    survivors = []
    lo, hi = 0, len(MUTATIONS)
    if argv:
        lo, hi = (int(x) for x in argv[0].split(":"))
    for name, rel, old, new in MUTATIONS[lo:hi]:
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            text = f.read()
        count = text.count(old)
        if count != 1:
            print("ОШИБКА мутации «{}»: вхождений {}".format(name, count))
            return 2
        work = tempfile.mkdtemp(prefix="mut-", dir=base)
        try:
            copy_project(os.path.join(work, "p"))
            proj = os.path.join(work, "p")
            path = os.path.join(proj, rel)
            with open(path, encoding="utf-8") as f:
                mutated = f.read().replace(old, new, 1)
            with open(path, "w", encoding="utf-8") as f:
                f.write(mutated)
            rc = run_suite(proj)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if rc == 0:
            survivors.append(name)
            print("ВЫЖИЛА: {}".format(name))
        else:
            print("убита: {}".format(name))
    print("мутаций: {}, выжило: {}".format(len(MUTATIONS), len(survivors)))
    if survivors:
        print("выжившие: " + "; ".join(survivors))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
