"""Проба замены в ТЕСТОВОМ кабинете: два прогона одной командой, жёсткие предохранители.

python3 -m metaexec.probe --config CFG --token-file F --account act_N --campaign ID --adset ID --workdir DIR [--api-version v23.0]

--config — настоящий config.json: --account должен быть в его "test_accounts" (иначе отказ до токена и сети).
Прогон 1: замена без обрыва (сверка, откат: новая на паузу, старая в исходный status).
Прогон 2: на том же adset с новым id предложения — обрыв сразу после паузы старой, повтор → РАЗБОР → откат.
Каждый прогон — своя папка DIR/run1, DIR/run2 (свой config и журнал; окно первого часа выключено).

Предохранители (проверяются перед КАЖДЫМ POST, обёртка графа):
- кампания по GET из этого кабинета, имя начинается с "TEST ", status == PAUSED;
- если кампания не на паузе (в том числе стала такой после включения новой): старую не трогаем,
  единственный POST — пауза своей новой группы; итог FAIL;
- POST только в группу этой кампании, в объявление такой группы или в <группа>/copies;
- группы из protected настоящего config этого кабинета — не трогаем;
- STOP-файлы настоящего data_dir (общий и STOP.<клиент> клиентов с этим кабинетом) — стоп;
- любой другой POST (кампания, кабинет, чужая группа) — отказ; статус кампании не пишется никогда.
Всё пишется в DIR/probe.log (без токена). В конце строка «ИТОГ: OK» или «ИТОГ: FAIL: причина».
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

from metaexec import proposal as P
from metaexec import replace as R
from metaexec.config import load_config
from metaexec.errors import Refusal
from metaexec.graph import Graph, GraphError, read_token
from metaexec.journal import Journal

ACCOUNT_RE = re.compile(r"act_[0-9]+")
DIGITS_RE = re.compile(r"[0-9]+")
PROBE_CLIENT = "probe"
PROBE_TAG = "probe"
TEST_PREFIX = "TEST "
GROUP_FIELDS = "id,name,status,effective_status,campaign_id,account_id,targeting,daily_budget"
GROUP_FIELDS_ATTR = GROUP_FIELDS + ",attribution_spec"
AD_FIELDS = "id,name,status,effective_status,source_ad_id,creative{id,effective_object_story_id}"
PAUSED, ACTIVE = "PAUSED", "ACTIVE"
LOG_NAME = "probe.log"
CFG_NAME = "config.json"
RUNS = (("run1", False), ("run2", True))


class ProbeStop(Refusal):
    """Предохранитель сработал: POST не уходит."""


class ProbeFail(Exception):
    """Проба не сошлась с ожидаемым (после POST): ИТОГ FAIL."""


class CampaignLost(ProbeFail):
    """Кампания не на паузе: старую не включаем, свою новую ставим на паузу."""


class _Interrupt(Exception):
    """Искусственный обрыв сразу после записи паузы старой группы (только для пробы)."""


class _ProbeJournal(Journal):
    """Журнал пробы; во втором прогоне обрывает запуск сразу после replace_old_paused."""

    def __init__(self, data_dir, interrupt=False):
        super().__init__(data_dir)
        self.interrupt = interrupt

    def append(self, rec):
        super().append(rec)
        if self.interrupt and rec.get("type") == R.TYPE and rec.get("event") == "replace_old_paused":
            raise _Interrupt()


class Log:
    """Вывод и DIR/probe.log. Токен не пишется."""

    def __init__(self, workdir, secrets):
        self.path = os.path.join(workdir, LOG_NAME)
        self.secrets = [s for s in secrets if s]

    def __call__(self, line):
        text = str(line)
        for s in self.secrets:
            text = text.replace(s, "***")
        print(text, flush=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(text + "\n")


class Guard:
    """Все проверки кабинета/кампании/групп. Каждый POST проходит через guard_post."""

    def __init__(self, graph, account, campaign, protected=(), stop_paths=()):
        self.g = graph
        self.account = account
        self.digits = account[len("act_"):]
        self.campaign = campaign
        self.protected = {str(x) for x in protected if x}
        self.stop_paths = list(stop_paths)
        self.own_new = None   # id своей новой группы (для паузы при потере паузы кампании)
        self.lost = False     # кампания стала не на паузе
        self.posts = []

    def campaign_state(self):
        """GET кампании из этого кабинета с именем TEST: (на паузе?, данные). Иначе ProbeStop."""
        c = self.g.get(self.campaign, {"fields": "id,account_id,name,status,effective_status"})
        if str(c.get("id")) != self.campaign or str(c.get("account_id")) != self.digits:
            raise ProbeStop("кампания {} не из кабинета {}".format(self.campaign, self.account))
        if not str(c.get("name", "")).startswith(TEST_PREFIX):
            raise ProbeStop("кампания не начинается с «TEST »: проба только в тестовой кампании")
        return c.get("status") == PAUSED, c

    def check_campaign(self):
        paused, c = self.campaign_state()
        if not paused:
            self.lost = True
            raise CampaignLost("кампания не на паузе (status {}): проба только при PAUSED".format(
                c.get("status")))
        return c

    def group(self, gid):
        g = self.g.get(gid, {"fields": GROUP_FIELDS})
        if str(g.get("id")) != str(gid) or str(g.get("account_id")) != self.digits \
                or str(g.get("campaign_id")) != self.campaign:
            raise ProbeStop("группа {} не группа этой кампании".format(gid))
        return g

    def guard_post(self, path, params):
        paused, _ = self.campaign_state()
        own_pause = (self.own_new is not None and path == self.own_new
                     and params == {"status": PAUSED})
        if not paused:
            self.lost = True
            if own_pause:  # единственный POST, который пропускаем при потере паузы кампании
                self.group(path)
                return
            raise CampaignLost("кампания не на паузе: POST не уходит, кроме паузы своей новой")
        if any(os.path.exists(p) for p in self.stop_paths):
            raise ProbeStop("STOP-файл настоящего data_dir: проба не пишет")
        if not isinstance(path, str) or path.startswith("act_"):
            raise ProbeStop("POST в кабинет запрещён")
        parts = path.split("/")
        if len(parts) > 2 or not all(DIGITS_RE.fullmatch(p) for p in parts[:1]):
            raise ProbeStop("путь POST не разрешён: {}".format(path))
        if parts[0] in self.protected:
            raise ProbeStop("группа {} защищена в config: проба её не трогает".format(parts[0]))
        if params and "campaign_id" in params and str(params["campaign_id"]) != self.campaign:
            raise ProbeStop("POST с чужой кампанией в параметрах запрещён")
        if len(parts) == 2:
            if parts[1] != "copies":
                raise ProbeStop("путь POST не разрешён: {}".format(path))
            self.group(parts[0])
            return
        oid = parts[0]
        if oid == self.campaign:
            raise ProbeStop("POST в кампанию запрещён: статус кампании не пишется")
        obj = self.g.get(oid, {"fields": "id,account_id,campaign_id"})  # группа или объявление
        if str(obj.get("account_id")) != self.digits or str(obj.get("campaign_id")) != self.campaign:
            raise ProbeStop("объект {} не из этой кампании".format(oid))
        try:
            ad = self.g.get(oid, {"fields": "id,adset_id"})  # у группы такого поля нет
        except GraphError:
            ad = None
        if ad and ad.get("adset_id"):  # объявление: его группа должна быть группой этой кампании
            self.group(str(ad["adset_id"]))
        else:
            self.group(oid)


class GuardedGraph:
    """Обёртка над Graph: GET как есть, POST только после Guard.guard_post."""

    def __init__(self, graph, guard):
        self.g = graph
        self.guard = guard

    def get(self, path, params=None):
        return self.g.get(path, params)

    def get_all(self, path, params=None):
        return self.g.get_all(path, params)

    def post(self, path, params=None):
        self.guard.guard_post(path, params)
        self.guard.posts.append(path)
        res = self.g.post(path, params)
        if params and params.get("status") == ACTIVE and not self.guard.campaign_state()[0]:
            self.guard.lost = True  # проверка кампании после включения
            raise CampaignLost("после включения кампания не на паузе")
        return res


def _prepare_workdir(workdir):
    if os.path.exists(workdir):
        if not os.path.isdir(workdir) or os.listdir(workdir):
            raise Refusal("--workdir должна быть новой пустой папкой")
    else:
        try:
            os.mkdir(workdir)
        except OSError:
            raise Refusal("--workdir: не удалось создать папку") from None


def _write_config(workdir, account, api_version, protected):
    data = os.path.join(workdir, "data")
    cfg = {"api_version": api_version, "live": True, "allow_budget": False,
           "daily_limit": 10, "daily_create_limit": 5, "data_dir": data,
           "approvers": [PROBE_TAG], "allow_replace": True, "auto_clients": [PROBE_CLIENT],
           "clients": {PROBE_CLIENT: {"account": account, "mode": "full",
                                      "protected": list(protected),
                                      "etalon_create_adsets": [], "etalon_copy_adsets": [],
                                      "budget_caps": {}, "preflight": {}}}}
    path = os.path.join(workdir, CFG_NAME)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    return load_config(path)


def _targeting_ages(group):
    t = group.get("targeting") or {}
    if not isinstance(t.get("age_min"), int) or not isinstance(t.get("age_max"), int):
        raise ProbeFail("в targeting группы нет age_min/age_max")
    return t["age_min"], t["age_max"], t


def _ads_report(log, gg, gid, label):
    ads = gg.get_all(gid + "/ads", {"fields": AD_FIELDS})
    log("{}: объявлений {}".format(label, len(ads)))
    for a in ads:
        cr = a.get("creative") or {}
        log("  ad {} status {} creative {} story {}".format(
            a.get("id"), a.get("status"), cr.get("id"), cr.get("effective_object_story_id")))
    return ads


def _attr_report(log, gg, gid):
    g = gg.get(gid, {"fields": GROUP_FIELDS_ATTR})
    log("attribution_spec у копии {}: {}".format(gid, "есть" if "attribution_spec" in g
                                                   else "нет"))


def _replace_path(ctx, interrupt):
    """Группа с объявлениями: замена с сужением возраста. interrupt — обрыв после паузы старой,
    повтор, РАЗБОР и откат; иначе замена без обрыва, сверка и откат."""
    log, gg, cfg, adset, now = ctx["log"], ctx["gg"], ctx["cfg"], ctx["adset"], ctx["now"]
    age_min, age_max, _ = _targeting_ages(ctx["group"])
    new_min = age_min + 1
    if new_min > age_max:
        raise ProbeFail("нельзя сузить возраст: {}..{}".format(age_min, age_max))
    pid = "probe-" + now.strftime("%Y%m%d%H%M%S") + ("-b" if interrupt else "-a")
    prop = {"id": pid, "issue": "HON-0", "client": PROBE_CLIENT, "account": ctx["account"],
            "created": now.isoformat(), "author": PROBE_TAG, "accepted": None,
            "reason": "проба замены в тестовом кабинете", "expected": "TEST-группа заменяется",
            "actions": [{"type": "replace_adset", "object": "adset", "object_id": adset,
                         "fix": {"type": "targeting_age",
                                 "from": {"age_min": age_min, "age_max": age_max},
                                 "to": {"age_min": new_min, "age_max": age_max}}}]}
    P.validate_proposal(prop)
    ph = P._hash(prop)
    aid = pid + "#1"
    ctx["aid"] = aid
    factory = lambda allow_post: gg  # noqa: E731 — проба всегда live, POST через обёртку
    data = cfg["data_dir"]
    jr = _ProbeJournal(data, interrupt)
    try:
        rc = R.run(prop, ph, cfg, jr, factory, True, now, out=log, window=False,
                   approve=lambda p, s, n: PROBE_TAG, sleep=ctx["sleep"], queue_check=False)
    except _Interrupt:
        log("обрыв имитирован: сразу после паузы старой группы")
        rc = R.resume(aid, cfg, Journal(data), factory, True, now, out=log, sleep=ctx["sleep"])
        if rc != R.EXIT_REVIEW:
            raise ProbeFail("после обрыва по правилу повтора ждём РАЗБОР, код {}".format(rc))
        _review_rollback(ctx, log, gg, adset, aid, data)
        return
    if interrupt:
        raise ProbeFail("обрыв после паузы старой не произошёл: повтор не проверен")
    if rc != R.EXIT_OK:
        raise ProbeFail("замена не завершилась (код {}), см. журнал {}".format(rc, data))
    evs = [r["event"] for r in Journal(data).records() if r.get("action_id") == aid]
    if not evs or evs[-1] != "replace_done":
        raise ProbeFail("журнал не заканчивается replace_done: {}".format(evs[-1:] or "пусто"))
    new = _copy_id_from_journal(ctx)
    if not new:
        raise ProbeFail("в журнале нет копии группы")
    ctx["new"] = new
    old_g = gg.get(adset, {"fields": GROUP_FIELDS})
    new_g = gg.get(new, {"fields": GROUP_FIELDS})
    if old_g.get("status") != PAUSED:
        raise ProbeFail("после замены старая группа не на паузе: {}".format(old_g.get("status")))
    if new_g.get("status") != ACTIVE:
        raise ProbeFail("после замены новая группа не ACTIVE: {}".format(new_g.get("status")))
    o_min, o_max, _ = _targeting_ages(old_g)
    n_min, n_max, _ = _targeting_ages(new_g)
    if (o_min, o_max) != (age_min, age_max):
        raise ProbeFail("старая группа изменилась по возрасту: {}..{}".format(o_min, o_max))
    if (n_min, n_max) != (new_min, age_max):
        raise ProbeFail("новая группа возраст {}..{}, ожидалось {}..{}".format(
            n_min, n_max, new_min, age_max))
    log("сверка: старая {} PAUSED, новая {} ACTIVE, возраст новой {}..{}".format(
        adset, new, n_min, n_max))
    _ads_report(log, gg, adset, "объявления старой")
    _ads_report(log, gg, new, "объявления копии")
    _attr_report(log, gg, new)


def _review_rollback(ctx, log, gg, adset, aid, data):
    """После обрыва повтор даёт РАЗБОР (не включает): проба откатывает свою тестовую группу —
    старая обратно в ACTIVE, новая остаётся на паузе."""
    new = None
    for r in Journal(data).records():
        if r.get("action_id") == aid and r.get("event") == "replace_copied":
            new = str(r.get("object_id"))
    if not new:
        raise ProbeFail("после обрыва в журнале нет копии группы")
    ctx["new"] = new
    gg.post(adset, {"status": ACTIVE})
    old_g = gg.get(adset, {"fields": GROUP_FIELDS})
    new_g = gg.get(new, {"fields": GROUP_FIELDS})
    if old_g.get("status") != ACTIVE or new_g.get("status") != PAUSED:
        raise ProbeFail("откат пробы: старая {}, новая {}".format(old_g.get("status"),
                                                              new_g.get("status")))
    log("обрыв: РАЗБОР по правилу повтора, включать нельзя; проба откатила старую в ACTIVE, "
        "новая {} на паузе".format(new))
    _attr_report(log, gg, new)


def _copy_id_from_journal(ctx):
    """id копии из журнала замены (replace_copied этого action_id) или None."""
    new = None
    for r in Journal(ctx["cfg"]["data_dir"]).records():
        if r.get("action_id") == ctx.get("aid") and r.get("event") == "replace_copied":
            new = str(r.get("object_id"))
    return new


def _rollback(ctx):
    """Сначала новую на паузу (с GET-подтверждением), потом старую в исходный status.
    Новая не на паузе — старую не трогаем, ПРОВЕРЬ РУКАМИ."""
    log, gg, adset, orig = ctx["log"], ctx["gg"], ctx["adset"], ctx["orig"]
    new = ctx.get("new")
    if new:
        if gg.get(new, {"fields": GROUP_FIELDS}).get("status") != PAUSED:
            gg.post(new, {"status": PAUSED})
        st_new = gg.get(new, {"fields": GROUP_FIELDS}).get("status")
        if st_new != PAUSED:
            log("ПРОВЕРЬ РУКАМИ: новая {} в статусе {}, старая {} не включена".format(
                new, st_new, adset))
            raise ProbeFail("откат: новая {} не на паузе ({}), ПРОВЕРЬ РУКАМИ".format(new, st_new))
    if gg.get(adset, {"fields": GROUP_FIELDS}).get("status") != orig:
        gg.post(adset, {"status": orig})
    st_old = gg.get(adset, {"fields": GROUP_FIELDS}).get("status")
    st_new = gg.get(new, {"fields": GROUP_FIELDS}).get("status") if new else None
    log("откат: старая {} {} (исходно {}), новая {} {}".format(adset, st_old, orig, new, st_new))
    if st_old != orig or (new and st_new != PAUSED):
        raise ProbeFail("откат не сошёлся: старая {}, новая {}".format(st_old, st_new))


def _campaign_lost(ctx, log):
    """Кампания не на паузе: старую не трогаем; свою новую — на паузу (единственный POST)."""
    gg, guard = ctx["gg"], ctx["guard"]
    try:
        new = ctx.get("new") or _copy_id_from_journal(ctx)
        if not new:
            log("кампания не на паузе: копии нет, ничего не включено")
            return
        ctx["new"] = new
        guard.own_new = new
        if gg.get(new, {"fields": GROUP_FIELDS}).get("status") != PAUSED:
            gg.post(new, {"status": PAUSED})
        st = gg.get(new, {"fields": GROUP_FIELDS}).get("status")
        log("кампания не на паузе: новая {} теперь {}, старая {} не включена".format(
            new, st, ctx["adset"]))
    except Exception as e:  # пауза не вышла — пишем, что видно
        log("кампания не на паузе, пауза своей новой не выполнена: " + type(e).__name__ +
            "; ПРОВЕРЬ РУКАМИ")


def _fail_rollback(ctx, log):
    """Ошибка или неожиданное исключение: id копии из журнала, если её нет в ctx, затем откат."""
    if ctx.get("orig") is None:
        return
    if not ctx.get("new"):
        try:
            ctx["new"] = _copy_id_from_journal(ctx)
        except Exception as je:  # журнал не прочитан: копию не знаем, старую не трогаем
            log("журнал не прочитан: " + type(je).__name__ + "; ПРОВЕРЬ РУКАМИ")
            return
    try:
        _rollback(ctx)
    except Exception as rb:  # откат не вышел — пишем, что видно
        log("откат не выполнен: " + type(rb).__name__)


def _probe_once(env, label, interrupt):
    """Один прогон в DIR/<label>. None — OK, иначе текст причины FAIL (откат сделан, если возможен)."""
    log, gg, guard, adset = env["log"], env["gg"], env["guard"], env["adset"]
    sub = os.path.join(env["workdir"], label)
    _prepare_workdir(sub)
    cfg = _write_config(sub, env["account"], env["api_version"], env["protected"])
    Journal(cfg["data_dir"]).init()
    guard.own_new = None
    guard.lost = False
    ctx = {"log": log, "gg": gg, "guard": guard, "cfg": cfg, "account": env["account"],
           "campaign": env["campaign"], "adset": adset, "now": env["now"], "new": None,
           "aid": None, "sleep": env["sleep"], "orig": None, "group": None}
    log("прогон {}: {}".format(label, "обрыв после паузы старой, повтор" if interrupt
                               else "замена без обрыва"))
    try:
        guard.check_campaign()
        log("кампания PAUSED, TEST: ок")
        group = gg.get(adset, {"fields": GROUP_FIELDS})
        guard.group(adset)
        orig = group.get("status")
        if orig not in (PAUSED, ACTIVE):
            raise ProbeFail("группа в статусе {}: проба только для ACTIVE/PAUSED".format(orig))
        ctx["orig"] = orig
        if not gg.get_all(adset + "/ads", {"fields": "id"}):
            raise ProbeFail("в группе нет объявлений: два прогона проверяют замену с объявлениями")
        log("снимок: группа {} status {}, ads {}".format(adset, orig, len(
            gg.get_all(adset + "/ads", {"fields": "id"}))))
        if orig == PAUSED:
            gg.post(adset, {"status": ACTIVE})
            if gg.get(adset, {"fields": GROUP_FIELDS}).get("status") != ACTIVE:
                raise ProbeFail("группу не удалось включить для пробы")
            log("группа включена для пробы (под паузой кампании показа нет)")
        ctx["group"] = gg.get(adset, {"fields": GROUP_FIELDS})
        _replace_path(ctx, interrupt)
        _rollback(ctx)
        guard.check_campaign()
        log("прогон {}: ок".format(label))
        return None
    except CampaignLost as e:
        _campaign_lost(ctx, log)
        return str(e)
    except (ProbeFail, Refusal, GraphError) as e:
        msg = getattr(e, "message", None) or str(e)
        if guard.lost:
            _campaign_lost(ctx, log)
        else:
            _fail_rollback(ctx, log)
        return msg
    except Exception as e:  # неожиданное исключение — тоже FAIL, с откатом
        if guard.lost:
            _campaign_lost(ctx, log)
        else:
            _fail_rollback(ctx, log)
        return "внутренняя ошибка: " + type(e).__name__


def run_probe(config_path, token_file, account, campaign, adset, workdir, api_version="v23.0",
              opener=None, now=None, out=print, graph_factory=None, sleep=None):
    """Два прогона. Возвращает 0 (ИТОГ: OK) или 1 (ИТОГ: FAIL)."""
    if not ACCOUNT_RE.fullmatch(account or ""):
        raise Refusal("--account вида act_<цифры>")
    if not DIGITS_RE.fullmatch(campaign or "") or not DIGITS_RE.fullmatch(adset or ""):
        raise Refusal("--campaign и --adset — числовые id")
    real = load_config(config_path)
    if account not in real.get("test_accounts", []):
        raise Refusal("--account нет в test_accounts настоящего config: проба только в тестовых "
                      "кабинетах")
    protected = [item for c in real["clients"].values() if c["account"] == account
                 for item in c["protected"]]
    stop_paths = [os.path.join(real["data_dir"], "STOP")] + [
        os.path.join(real["data_dir"], "STOP." + k) for k, c in real["clients"].items()
        if c["account"] == account]
    _prepare_workdir(workdir)
    token = read_token(token_file)
    log = Log(workdir, [token])
    if now is None:
        now = datetime.now(timezone.utc)
    if graph_factory is not None:  # подмена для тестов на fakemeta; в проде не задаётся
        graph = graph_factory(True)
    else:
        graph = Graph(token, version=api_version, allow_post=True, opener=opener)
    guard = Guard(graph, account, campaign, protected=[p.get("id") for p in protected],
                  stop_paths=stop_paths)
    env = {"log": log, "gg": GuardedGraph(graph, guard), "guard": guard, "workdir": workdir,
           "account": account, "campaign": campaign, "adset": adset, "now": now,
           "api_version": api_version, "protected": protected, "sleep": sleep or time.sleep}
    log("проба {} кампания {} группа {} workdir {}".format(account, campaign, adset, workdir))
    try:
        for label, interrupt in RUNS:
            msg = _probe_once(env, label, interrupt)
            if msg is not None:
                log("ИТОГ: FAIL: " + msg)
                return 1
        guard.check_campaign()
        log("ИТОГ: OK")
        return 0
    finally:
        log("POST за пробу: {}".format(len(guard.posts)))


def main(argv=None, opener=None, now=None, out=print):
    p = argparse.ArgumentParser(prog="metaexec.probe")
    p.add_argument("--config", required=True, help="настоящий config.json (test_accounts)")
    p.add_argument("--token-file", required=True)
    p.add_argument("--account", required=True, help="act_N из test_accounts")
    p.add_argument("--campaign", required=True, help="id тестовой кампании «TEST …»")
    p.add_argument("--adset", required=True, help="id группы в этой кампании")
    p.add_argument("--workdir", required=True, help="новая пустая папка")
    p.add_argument("--api-version", default="v23.0")
    args = p.parse_args(argv)
    try:
        return run_probe(args.config, args.token_file, args.account, args.campaign, args.adset,
                         args.workdir, api_version=args.api_version, opener=opener, now=now,
                         out=out)
    except Refusal as e:
        out("ИТОГ: FAIL: " + str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
