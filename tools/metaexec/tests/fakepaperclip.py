"""Поддельный Paperclip для тестов: без сети, записывает запросы."""

import json
from urllib.parse import parse_qs, urlsplit

from metaexec.approval import Denied, _parse_ts

# Тестовые ID: в боевом config.json (paperclip_company_id / paperclip_teamlead_id), см. config.example.json
COMPANY_ID = "00000000-0000-0000-0000-000000000000"
TEAMLEAD_ID = "00000000-0000-0000-0000-000000000001"
HON = "HON-42"
ISSUE_UUID = "00000000-0000-0000-0000-000000000002"
COMMENT_ID = "c-accept-1"
EXEC_ID = "00000000-0000-0000-0000-000000000003"  # исполнитель (returnAssignee), не Тимлид
DECISION_ID = "00000000-0000-0000-0000-000000000004"
STAGE_ID = "00000000-0000-0000-0000-000000000005"


def good_issue(hon=HON, description="metaexec: acme p1"):
    """Настоящая форма задачи Paperclip после одобрения."""
    return {"id": ISSUE_UUID, "identifier": hon, "companyId": COMPANY_ID,
            "status": "done", "assigneeAgentId": TEAMLEAD_ID, "description": description,
            "executionState": {
                "status": "completed", "lastDecisionId": DECISION_ID,
                "lastDecisionOutcome": "approved", "currentStageId": None,
                "changesRequestedCount": 0, "completedStageIds": [STAGE_ID],
                "returnAssignee": {"type": "agent", "agentId": EXEC_ID}}}


def accept_comment(sha, at="2026-12-22T11:00:00.123Z", cid=COMMENT_ID, body=None):
    """Настоящая форма комментария; updatedAt = createdAt (не правился)."""
    return {"id": cid, "companyId": COMPANY_ID, "issueId": ISSUE_UUID,
            "authorAgentId": TEAMLEAD_ID, "authorUserId": None, "authorType": "agent",
            "derivedAuthorAgentId": TEAMLEAD_ID, "derivedAuthorSource": None,
            "body": body if body is not None else "принято sha256:" + sha,
            "deletedAt": None, "createdAt": at, "updatedAt": at}


def good_comments(sha):
    return [accept_comment(sha)]


class _Resp:
    def __init__(self, status, data):
        self.status = status
        self._data = data

    def read(self):
        return self._data


def _sort_key(c):
    dt = _parse_ts(c.get("createdAt"))
    return (dt is not None, dt.timestamp() if dt is not None else 0.0)


class FakePaperclip:
    """Callable opener(req, timeout). issue/comments — объекты, отдаются как JSON.

    Честный сервер: комментарии сортируются по createdAt по order (по умолчанию desc),
    режутся по limit из запроса. cut=N режет до N после сортировки (desc: остаются новейшие).
    ignore_order=True: order игнорируется, список идёт как передан (режется по cut).
    """

    def __init__(self, issue=None, comments=None, status=200, exc=None, raw=None,
                 cut=None, ignore_order=False):
        self.issue = issue if issue is not None else good_issue()
        self.comments = comments if comments is not None else []
        self.status = status
        self.exc = exc
        self.raw = raw
        self.cut = cut
        self.ignore_order = ignore_order
        self.requests = []  # (метод, url, заголовки)

    def _arrange(self, lst, query):
        if not all(isinstance(c, dict) for c in lst):
            return lst
        if not self.ignore_order:
            desc = query.get("order", ["desc"])[0] != "asc"
            lst = sorted(lst, key=_sort_key, reverse=desc)
        if self.cut is not None:
            lst = lst[:self.cut]
        if "limit" in query:
            lst = lst[:int(query["limit"][0])]
        return lst

    def _comments_body(self, url):
        query = parse_qs(urlsplit(url).query)
        body = self.comments
        if isinstance(body, list):
            return self._arrange(body, query)
        if isinstance(body, dict):
            body = dict(body)
            for key in ("comments", "items", "data"):
                if key in body and isinstance(body[key], list):
                    body[key] = self._arrange(body[key], query)
                    break
        return body

    def __call__(self, req, timeout):
        self.requests.append((req.get_method(), req.full_url, dict(req.header_items())))
        if self.exc is not None:
            raise self.exc
        if self.raw is not None:
            return _Resp(self.status, self.raw)
        if "/comments" in req.full_url:
            body = self._comments_body(req.full_url)
        else:
            body = self.issue
        return _Resp(self.status, json.dumps(body).encode("utf-8"))


def approve_ok(prop, sha, now):
    """Приёмка пройдена: accepted_by = 'teamlead' (как в старых тестах журнала)."""
    return "teamlead"


def approve_denied(msg="приёмка не найдена"):
    def approve(prop, sha, now):
        raise Denied(msg)
    return approve
