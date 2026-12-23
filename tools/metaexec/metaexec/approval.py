"""Приёмка предложения через Paperclip: только чтение (GET), строгая проверка.

Приёмка = решение Тимлида в задаче HON-N (approved) и комментарий Тимлида
строкой «принято sha256:<хэш файла>» (для создания и копирования — «принято sha256:<хэш файла> plan:<план>»). Поле accepted в файле ничего не доказывает.
Любой непонятный ответ = Unavailable, любое нарушенное условие = Denied.
"""

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from metaexec.errors import Refusal

BASE = "http://127.0.0.1:3100"
COMMENTS_LIMIT = 500
MAX_ACCEPT_AHEAD = timedelta(minutes=5)
MAX_ACCEPT_AGE = timedelta(hours=48)
MAX_EDIT_AFTER_CREATE = timedelta(seconds=5)
TEAMLEAD_WORDS = ("teamlead", "team lead", "тимлид")
# Действия, у которых строка приёмки обязана нести plan-hash (план создания из dry-run).
PLAN_TYPES = ("create_campaign", "create_adset", "copy_adset")

_ISO_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?"
    r"(Z|z|[+-][0-9]{2}:[0-9]{2})")


class Denied(Refusal):
    """Ответ Paperclip получен, приёмки нет."""


class Rejected(Denied):
    """Явный отказ: задача связана с заявкой и Тимлид вернул её или задачу отменили.
    Текст — как у Denied (перечень проблем); why — короткая причина отказа для авто-очереди."""
    why = None


class Unavailable(Refusal):
    """Paperclip недоступен или ответ непонятен."""


class Accepted(str):
    """Кто принял (строка paperclip:<HON-N>:<comment_id>) + plan из строки приёмки.

    plan — план sha256 из строки «принято sha256:<файл> plan:<план>» или None (простые действия).
    """
    plan = None


def _require_ids(company_id, teamlead_id):
    """ID компании и Тимлида берутся из config. Нет любого = отказ до любых сравнений и запросов."""
    if not isinstance(company_id, str) or not company_id:
        raise Unavailable("приёмка: в config не задан paperclip_company_id")
    if not isinstance(teamlead_id, str) or not teamlead_id:
        raise Unavailable("приёмка: в config не задан paperclip_teamlead_id")


def needs_plan(prop):
    """Есть создание или копирование: строка приёмки обязана содержать plan-hash."""
    return any(isinstance(a, dict) and a.get("type") in PLAN_TYPES
               for a in prop.get("actions") or [])


def read_key(path):
    """Первое слово файла. Нет файла или пусто = Unavailable."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        raise Unavailable("ключ Paperclip: не удалось прочитать файл") from None
    parts = text.split()
    if not parts:
        raise Unavailable("ключ Paperclip: файл пуст")
    return parts[0]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_urlopener():
    """Без прокси из окружения и без редиректов."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class Client:
    """Только GET. Ключ уходит только в заголовок Authorization."""

    def __init__(self, key, opener=None, timeout=30):
        if not isinstance(key, str) or not key:
            raise Unavailable("ключ Paperclip пуст")
        self._key = key
        self._timeout = timeout
        if opener is None:
            opener = lambda req, t: build_urlopener().open(req, timeout=t)  # noqa: E731
        self._opener = opener

    def _get(self, path):
        req = urllib.request.Request(
            BASE + path, method="GET",
            headers={"Authorization": "Bearer " + self._key, "Accept": "application/json"})
        try:
            resp = self._opener(req, self._timeout)
            status = getattr(resp, "status", 200)
            if status != 200:
                raise Unavailable("Paperclip ответил HTTP {}".format(status))
            return json.loads(resp.read().decode("utf-8"))
        except Unavailable:
            raise
        except urllib.error.HTTPError as e:
            raise Unavailable("Paperclip ответил HTTP {}".format(e.code)) from None
        except Exception:
            raise Unavailable("Paperclip недоступен или ответ непонятен") from None

    def get_issue(self, hon):
        return self._get("/api/issues/" + hon)

    def get_comments(self, hon):
        return self._get("/api/issues/{}/comments?order=desc&limit={}".format(
            hon, COMMENTS_LIMIT))


def _parse_ts(value):
    """ISO с поясом -> datetime, иначе None."""
    if not isinstance(value, str) or not _ISO_RE.fullmatch(value):
        return None
    text = value[:-1] + "+00:00" if value[-1] in "Zz" else value
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt


ORDER_MSG = "комментарии не в порядке desc, полнота не проверена"


def _comment_list(comments):
    """Терпимо к обёртке, строго к содержимому. Неполная выборка = Unavailable.

    Список должен идти по createdAt по убыванию (равные допустимы), иначе полнота
    не проверена: самые новые могли быть срезаны.
    """
    if isinstance(comments, dict):
        for key in ("hasMore", "nextCursor", "has_more"):
            if comments.get(key):
                raise Unavailable("выборка комментариев неполная")
        lst = None
        for key in ("comments", "items", "data"):
            if key in comments:
                lst = comments[key]
                break
        if not isinstance(lst, list):
            raise Unavailable("ответ комментариев непонятен")
    elif isinstance(comments, list):
        lst = comments
    else:
        raise Unavailable("ответ комментариев непонятен")
    if len(lst) >= COMMENTS_LIMIT:
        raise Unavailable("комментариев слишком много")
    prev = None
    for c in lst:
        if not isinstance(c, dict):
            raise Unavailable("комментарий непонятного вида")
        dt = _parse_ts(c.get("createdAt"))
        if dt is None or (prev is not None and dt > prev):
            raise Unavailable(ORDER_MSG)
        prev = dt
    return lst


def _deleted(c):
    return c.get("deletedAt") not in (None, "")


def _unedited(c, created):
    """updatedAt не позже createdAt + 5 с; нет или не разбирается = нельзя."""
    upd = _parse_ts(c.get("updatedAt"))
    return upd is not None and upd - created <= MAX_EDIT_AFTER_CREATE


def evaluate(issue, comments, prop, sha, now, company_id=None, teamlead_id=None):
    """(problems, comment_id|None). Пустой problems = приёмка есть."""
    problems, cid, _plan = _evaluate(issue, comments, prop, sha, now, company_id, teamlead_id)
    return problems, cid


def _evaluate(issue, comments, prop, sha, now, company_id=None, teamlead_id=None):
    """(problems, comment_id|None, plan|None). Пустой problems = приёмка есть."""
    _require_ids(company_id, teamlead_id)
    if not isinstance(issue, dict):
        raise Unavailable("ответ задачи непонятен")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise Refusal("now: нужно время с часовым поясом")
    lst = _comment_list(comments)
    problems = []

    if issue.get("identifier") != prop["issue"]:
        problems.append("задача: identifier не совпадает с issue предложения")
    want = "metaexec: {} {}".format(prop["client"], prop["id"])
    desc = issue.get("description")
    desc_lines = [x.strip() for x in desc.split("\n")] if isinstance(desc, str) else []
    if want not in desc_lines:
        problems.append("задача не связана с предложением: в description нет строки «{}»".format(
            want))
    if issue.get("companyId") != company_id:
        problems.append("задача не из нашей компании")
    if issue.get("status") != "done":
        problems.append("задача не в статусе done (status)")
    state = issue.get("executionState")
    if not isinstance(state, dict):
        problems.append("executionState: не объект")
        state = {}
    if state.get("status") != "completed":
        problems.append("executionState.status не completed")
    if state.get("lastDecisionOutcome") != "approved":
        problems.append("решение по задаче не approved (lastDecisionOutcome)")
    ra = state.get("returnAssignee")
    if not isinstance(ra, dict) or ra.get("type") != "agent":
        problems.append("исполнитель не указан или не agent (returnAssignee)")
    else:
        ag = ra.get("agentId")
        if not isinstance(ag, str) or not ag:
            problems.append("у исполнителя нет agentId (returnAssignee)")
        elif ag == teamlead_id:
            problems.append("исполнитель задачи — Тимлид")
    author = prop["author"]
    if author == teamlead_id:
        problems.append("автор предложения — Тимлид")
    low_author = author.casefold()
    if any(w in low_author for w in TEAMLEAD_WORDS):
        problems.append("автор предложения похож на Тимлида")

    marker = "принято sha256:" + sha
    plan_req = needs_plan(prop)
    plan_re = re.compile(re.escape(marker) + r" plan:([0-9a-f]{64})")
    issue_id = issue.get("id")

    def in_task(c):
        c_issue = c.get("issueId")
        return not (c_issue not in (None, "") and issue_id not in (None, "")
                    and c_issue != issue_id)

    def body_of(c):
        body = c.get("body")
        return body.strip() if isinstance(body, str) else None

    def is_ours(c):
        """Строка приёмки этого файла: для create/copy — с plan, иначе точная строка."""
        b = body_of(c)
        if b is None:
            return False
        if plan_req:
            return plan_re.fullmatch(b) is not None
        return b == marker

    def plan_of(c):
        m = plan_re.fullmatch(body_of(c) or "")
        return m.group(1) if m else None

    tl = [c for c in lst if c.get("authorAgentId") == teamlead_id and not _deleted(c)
          and in_task(c)]
    cands = [c for c in tl if is_ours(c)]

    chosen = None
    if not cands:
        if plan_req and any(body_of(c) == marker for c in tl):
            problems.append("строка приёмки без plan-hash: для создания и копирования нужна "
                            "строка «принято sha256:<хэш> plan:<план sha256 из dry-run>»")
        else:
            problems.append("нет комментария Тимлида «{}»".format(
                marker + (" plan:<план sha256 из dry-run>" if plan_req else "")))
    else:
        parsed = []
        for c in cands:
            dt = _parse_ts(c.get("createdAt"))
            if dt is not None and _unedited(c, dt):
                parsed.append((dt, c))
        if not parsed:
            problems.append("комментарий о приёмке изменён после отправки "
                            "или у него нет разбираемого updatedAt")
        else:
            chosen = max(parsed, key=lambda pair: pair[0])

    if chosen is not None:
        dt, c = chosen
        cid = c.get("id")
        if not isinstance(cid, str) or not cid:
            problems.append("у комментария о приёмке нет id")
            cid = None
        if now - dt > MAX_ACCEPT_AGE:
            problems.append("приёмка старше 48 часов")
        if dt > now + MAX_ACCEPT_AHEAD:
            problems.append("приёмка в будущем (больше чем на 5 минут)")
        # Любой другой комментарий Тимлида в этой задаче, созданный не раньше приёмки
        # или правленный позже неё (в том числе удалённый), отменяет приёмку.
        # Точный повтор строки приёмки не отменяет. Непонятная дата = отмена.
        for r in lst:
            if r is c or r.get("authorAgentId") != teamlead_id or not in_task(r):
                continue
            if is_ours(r):
                continue
            rdt = _parse_ts(r.get("createdAt"))
            udt = _parse_ts(r.get("updatedAt"))
            if rdt is None or rdt >= dt or udt is None or udt > dt:
                problems.append("приёмка отозвана Тимлидом: более поздний или "
                                "изменённый комментарий Тимлида")
                break
        plan = plan_of(c) if plan_req else None
        return problems, cid, plan
    return problems, None, None


REJECT_OUTCOMES = ("rejected", "changes_requested")


def _explicit_reject(issue, prop, company_id):
    """Текст явного отказа или None. Задача должна быть связана с заявкой: identifier, строка
    «metaexec: <client> <id>» в description и наша companyId. Отказ: lastDecisionOutcome в
    REJECT_OUTCOMES или status cancelled."""
    if not isinstance(issue, dict):
        return None
    if issue.get("identifier") != prop["issue"] or issue.get("companyId") != company_id:
        return None
    want = "metaexec: {} {}".format(prop["client"], prop["id"])
    desc = issue.get("description")
    desc_lines = [x.strip() for x in desc.split("\n")] if isinstance(desc, str) else []
    if want not in desc_lines:
        return None
    state = issue.get("executionState")
    outcome = state.get("lastDecisionOutcome") if isinstance(state, dict) else None
    if outcome in REJECT_OUTCOMES:
        return "решение Тимлида: {} (lastDecisionOutcome)".format(outcome)
    if issue.get("status") == "cancelled":
        return "задача отменена (status cancelled)"
    return None


def check(client, prop, sha, now, company_id=None, teamlead_id=None):
    """Accepted('paperclip:<HON-N>:<comment_id>', plan) при приёмке, иначе Denied.

    company_id и teamlead_id — из config (paperclip_company_id, paperclip_teamlead_id).
    Нет любого из них = Unavailable до запросов к Paperclip.
    Явный отказ (см. _explicit_reject) — Rejected, он же Denied: прочие вызывающие видят то же.
    """
    _require_ids(company_id, teamlead_id)
    hon = prop["issue"]
    issue = client.get_issue(hon)
    comments = client.get_comments(hon)
    problems, cid, plan = _evaluate(issue, comments, prop, sha, now, company_id, teamlead_id)
    if problems or cid is None:
        text = "; ".join(problems) or "приёмка не найдена"
        why = _explicit_reject(issue, prop, company_id)
        if why is not None:  # текст тот же, что у Denied; причина отказа — в why
            err = Rejected(text)
            err.why = why
            raise err
        raise Denied(text)
    who = Accepted("paperclip:{}:{}".format(hon, cid))
    who.plan = plan
    return who
