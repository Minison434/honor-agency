"""Приёмка через Paperclip (metaexec/approval.py) и вход владельца --owner-ok.

Сети нет: только поддельный opener. Во всех отказах: 0 запросов кроме GET,
фабрика графа не вызвана, ключ не попадает в текст ошибок.
"""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import traceback
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock

from metaexec import approval as A
from metaexec import cli
from metaexec.approval import Client, Denied, Unavailable
from metaexec.errors import Refusal
from tests.fakepaperclip import (COMMENT_ID, COMPANY_ID, EXEC_ID, TEAMLEAD_ID, FakePaperclip,
                                 accept_comment, approve_denied, approve_ok, good_comments,
                                 good_issue)
from tests.test_cli import CliBase, make_cfg
from tests.test_executor import ACC, NOW, Base, create_campaign, make_prop, rename

SHA = "ab" * 32
KEY = "PAPERCLIP-KEY-SECRET-42"
OTHER = "00000000-0000-0000-0000-000000000006"
IDS = {"company_id": COMPANY_ID, "teamlead_id": TEAMLEAD_ID}


def base_prop(**over):
    prop = {"id": "p1", "client": "acme", "account": ACC, "created": "2026-12-22T10:00:00+00:00",
            "author": "bot", "issue": "HON-42", "accepted": None, "reason": "тест",
            "expected": "тест", "actions": [{"type": "pause", "object": "ad", "object_id": "1"}]}
    prop.update(over)
    return prop


class _Base(unittest.TestCase):
    def check_with(self, issue=None, comments=None, prop=None, **fp_kwargs):
        issue = good_issue() if issue is None else issue
        comments = good_comments(SHA) if comments is None else comments
        self.fp = FakePaperclip(issue=issue, comments=comments, **fp_kwargs)
        return A.check(Client(KEY, opener=self.fp), prop or base_prop(), SHA, NOW, **IDS)

    def assertDenied(self, part=None, **kw):
        with self.assertRaises(Denied) as cm:
            self.check_with(**kw)
        if part is not None:
            self.assertIn(part, str(cm.exception))
        self.assertTrue(self.fp.requests)
        self.assertEqual({m for m, _, _ in self.fp.requests}, {"GET"})

    def assertUnavailable(self, **kw):
        with self.assertRaises(Unavailable):
            self.check_with(**kw)
        self.assertTrue(self.fp.requests)
        self.assertEqual({m for m, _, _ in self.fp.requests}, {"GET"})

    def comment(self, **over):
        c = accept_comment(SHA)
        c.update(over)
        if "createdAt" in over and "updatedAt" not in over:
            c["updatedAt"] = over["createdAt"]  # не правился после отправки
        return c


class CheckPassTests(_Base):
    def test_success_returns_paperclip_id(self):
        self.assertEqual(self.check_with(), "paperclip:HON-42:" + COMMENT_ID)
        self.assertEqual({m for m, _, _ in self.fp.requests}, {"GET"})

    def test_requests_are_get_with_bearer_and_paths(self):
        self.check_with()
        urls = [u for _, u, _ in self.fp.requests]
        self.assertEqual(urls, [
            A.BASE + "/api/issues/HON-42",
            A.BASE + "/api/issues/HON-42/comments?order=desc&limit=500"])
        for _, _, headers in self.fp.requests:
            self.assertEqual(headers.get("Authorization"), "Bearer " + KEY)

    def test_marker_line_inside_multiline_body_with_crlf_denied(self):
        body = "статус ок\r\nпринято sha256:" + SHA + "\r\nспасибо"
        self.assertDenied("нет комментария", comments=[self.comment(body=body)])

    def test_exactly_48h_old_is_ok(self):
        at = (NOW - timedelta(hours=48)).isoformat()
        self.assertEqual(self.check_with(comments=[self.comment(createdAt=at)]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_exactly_5_min_ahead_is_ok(self):
        at = (NOW + timedelta(minutes=5)).isoformat()
        self.assertEqual(self.check_with(comments=[self.comment(createdAt=at)]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_wrapper_dict_with_items_or_data(self):
        for key in ("comments", "items", "data"):
            with self.subTest(key=key):
                self.assertEqual(self.check_with(comments={key: good_comments(SHA)}),
                                 "paperclip:HON-42:" + COMMENT_ID)

    def test_revocation_before_acceptance_does_not_count(self):
        old = self.comment(body="отозвано sha256:" + SHA, createdAt="2026-12-22T10:30:00Z",
                           id="c-old")
        self.assertEqual(self.check_with(comments=[old] + good_comments(SHA)),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_revocation_by_other_author_does_not_count(self):
        rev = self.comment(body="отозвано sha256:" + SHA, authorAgentId=OTHER,
                           createdAt="2026-12-22T11:30:00Z", id="c-r")
        self.assertEqual(self.check_with(comments=good_comments(SHA) + [rev]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_acceptance_without_issue_id_counts(self):
        c = self.comment()
        del c["issueId"]
        self.assertEqual(self.check_with(comments=[c]), "paperclip:HON-42:" + COMMENT_ID)


class IssueConditionTests(_Base):
    def test_identifier_wrong(self):
        self.assertDenied("identifier", issue=dict(good_issue(), identifier="HON-43"))

    def test_identifier_missing(self):
        issue = good_issue()
        del issue["identifier"]
        self.assertDenied("identifier", issue=issue)

    def test_company_wrong(self):
        self.assertDenied("компании", issue=dict(good_issue(), companyId=OTHER))

    def test_company_missing(self):
        issue = good_issue()
        del issue["companyId"]
        self.assertDenied("компании", issue=issue)

    def test_outcome_not_approved(self):
        issue = good_issue()
        issue["executionState"] = {"lastDecisionOutcome": "rejected"}
        self.assertDenied("approved", issue=issue)

    def test_execution_state_missing(self):
        issue = good_issue()
        del issue["executionState"]
        self.assertDenied("approved", issue=issue)

    def test_execution_state_not_dict(self):
        self.assertDenied("approved", issue=dict(good_issue(), executionState="approved"))

    def state(self, **over):
        st = dict(good_issue()["executionState"])
        st.update(over)
        return st

    def test_status_not_done(self):
        self.assertDenied("статусе done", issue=dict(good_issue(), status="in_review"))

    def test_status_missing(self):
        issue = good_issue()
        del issue["status"]
        self.assertDenied("статусе done", issue=issue)

    def test_execution_status_not_completed(self):
        self.assertDenied("executionState.status",
                          issue=dict(good_issue(), executionState=self.state(status="running")))

    def test_execution_status_missing(self):
        st = self.state()
        del st["status"]
        self.assertDenied("executionState.status", issue=dict(good_issue(), executionState=st))

    def test_return_assignee_missing(self):
        st = self.state()
        del st["returnAssignee"]
        self.assertDenied("returnAssignee", issue=dict(good_issue(), executionState=st))

    def test_return_assignee_not_dict(self):
        self.assertDenied("returnAssignee",
                          issue=dict(good_issue(), executionState=self.state(returnAssignee="agent")))

    def test_return_assignee_type_not_agent(self):
        ra = {"type": "user", "agentId": EXEC_ID}
        self.assertDenied("не agent", issue=dict(good_issue(), executionState=self.state(returnAssignee=ra)))

    def test_return_assignee_type_missing(self):
        ra = {"agentId": EXEC_ID}
        self.assertDenied("не agent", issue=dict(good_issue(), executionState=self.state(returnAssignee=ra)))

    def test_return_assignee_agent_id_missing(self):
        ra = {"type": "agent"}
        self.assertDenied("нет agentId", issue=dict(good_issue(), executionState=self.state(returnAssignee=ra)))

    def test_return_assignee_agent_id_empty(self):
        ra = {"type": "agent", "agentId": ""}
        self.assertDenied("нет agentId", issue=dict(good_issue(), executionState=self.state(returnAssignee=ra)))

    def test_return_assignee_agent_id_not_string(self):
        ra = {"type": "agent", "agentId": 7}
        self.assertDenied("нет agentId", issue=dict(good_issue(), executionState=self.state(returnAssignee=ra)))

    def test_return_assignee_is_teamlead(self):
        ra = {"type": "agent", "agentId": TEAMLEAD_ID}
        self.assertDenied("Тимлид", issue=dict(good_issue(), executionState=self.state(returnAssignee=ra)))

    def test_assignee_agent_id_ignored(self):
        # assigneeAgentId в настоящей форме = Тимлид; по нему ничего не проверяем
        issue = good_issue()
        del issue["assigneeAgentId"]
        self.assertEqual(self.check_with(issue=issue), "paperclip:HON-42:" + COMMENT_ID)

    def test_several_problems_each_listed(self):
        issue = dict(good_issue(), status="in_review")
        st = self.state(status="running", lastDecisionOutcome="rejected")
        with self.assertRaises(Denied) as cm:
            self.check_with(issue=dict(issue, executionState=st))
        msg = str(cm.exception)
        for part in ("статусе done", "executionState.status", "approved"):
            self.assertIn(part, msg)


class AuthorTests(_Base):
    def test_author_is_teamlead_id(self):
        self.assertDenied("автор", prop=base_prop(author=TEAMLEAD_ID))

    def test_author_names(self):
        for name in ("Тимлид", "teamlead", "TeamLead", "team lead", "ТИМЛИД агент"):
            with self.subTest(name=name):
                self.assertDenied("похож на Тимлида", prop=base_prop(author=name))

    def test_author_normal_ok(self):
        self.assertEqual(self.check_with(prop=base_prop(author="claude-agent")),
                         "paperclip:HON-42:" + COMMENT_ID)


class CommentConditionTests(_Base):
    def test_no_comments_at_all(self):
        self.assertDenied("нет комментария Тимлида", comments=[])

    def test_comment_by_other_author(self):
        self.assertDenied("нет комментария Тимлида",
                          comments=[self.comment(authorAgentId=OTHER)])

    def test_comment_without_author(self):
        c = self.comment()
        del c["authorAgentId"]
        self.assertDenied("нет комментария Тимлида", comments=[c])

    def test_wrong_hash(self):
        self.assertDenied("нет комментария Тимлида",
                          comments=[self.comment(body="принято sha256:" + "cd" * 32)])

    def test_extra_text_on_same_line(self):
        self.assertDenied("нет комментария Тимлида",
                          comments=[self.comment(body="принято sha256:" + SHA + " спасибо")])

    def test_extra_text_before_marker(self):
        self.assertDenied("нет комментария Тимлида",
                          comments=[self.comment(body="ок: принято sha256:" + SHA)])

    def test_case_differs(self):
        self.assertDenied("нет комментария Тимлида",
                          comments=[self.comment(body="Принято sha256:" + SHA)])

    def test_leading_space_ok_after_strip(self):
        # приёмка = тело целиком после strip; пробелы по краям не мешают
        self.assertEqual(self.check_with(comments=[self.comment(body=" принято sha256:" + SHA)]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_body_not_string(self):
        self.assertDenied("нет комментария Тимлида", comments=[self.comment(body=None)])

    def test_deleted_comment_not_counted(self):
        self.assertDenied("нет комментария Тимлида",
                          comments=[self.comment(deletedAt="2026-12-22T11:30:00Z")])

    def test_deleted_marker_only_counts_if_not_deleted(self):
        comments = [self.comment(deletedAt="2026-12-22T11:30:00Z", id="c-del"),
                    self.comment(id="c-live")]
        self.assertEqual(self.check_with(comments=comments), "paperclip:HON-42:c-live")

    def test_comment_for_other_issue_not_counted(self):
        self.assertDenied("нет комментария Тимлида",
                          comments=[self.comment(issueId=OTHER)])

    def test_comment_without_id(self):
        c = self.comment()
        del c["id"]
        self.assertDenied("нет id", comments=[c])

    def test_comment_created_at_missing(self):
        c = self.comment()
        del c["createdAt"]
        self.assertUnavailable(comments=[c])

    def test_comment_created_at_no_zone(self):
        self.assertUnavailable(comments=[self.comment(createdAt="2026-12-22T11:00:00")])

    def test_comment_created_at_garbage(self):
        self.assertUnavailable(comments=[self.comment(createdAt="вчера")])

    def test_too_old_48h(self):
        at = (NOW - timedelta(hours=48, seconds=1)).isoformat()
        self.assertDenied("старше 48 часов", comments=[self.comment(createdAt=at)])

    def test_from_the_future(self):
        at = (NOW + timedelta(minutes=5, seconds=1)).isoformat()
        self.assertDenied("в будущем", comments=[self.comment(createdAt=at)])

    def test_comment_not_dict_is_unavailable(self):
        self.assertUnavailable(comments=["принято"])

    def test_author_only_authorAgentId_counts(self):
        # derivedAuthorAgentId = Тимлид не считается автором
        c = self.comment(authorAgentId=None, derivedAuthorAgentId=TEAMLEAD_ID)
        self.assertDenied("нет комментария Тимлида", comments=[c])

    def test_edited_after_send_by_more_than_5s_not_counted(self):
        c = self.comment(updatedAt="2026-12-22T11:00:06.123Z")
        self.assertDenied("изменён после отправки", comments=[c])

    def test_edited_exactly_5s_is_ok(self):
        c = self.comment(updatedAt="2026-12-22T11:00:05.123Z")
        self.assertEqual(self.check_with(comments=[c]), "paperclip:HON-42:" + COMMENT_ID)

    def test_updated_at_missing_not_counted(self):
        c = self.comment()
        del c["updatedAt"]
        self.assertDenied("updatedAt", comments=[c])

    def test_updated_at_null_not_counted(self):
        self.assertDenied("updatedAt", comments=[self.comment(updatedAt=None)])

    def test_updated_at_garbage_not_counted(self):
        self.assertDenied("updatedAt", comments=[self.comment(updatedAt="вчера")])

    def test_edited_comment_does_not_hide_valid_one(self):
        bad = self.comment(updatedAt="2026-12-22T11:10:00Z", id="c-edited")
        self.assertEqual(self.check_with(comments=[bad] + good_comments(SHA)),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_multiline_marker_with_text_before_and_after_crlf_denied(self):
        body = "Проверил предложение.\r\nпринято sha256:" + SHA + "\r\nЖду запуска."
        self.assertDenied("нет комментария", comments=[self.comment(body=body)])


class RevocationTests(_Base):
    def revoke(self, body=None, **over):
        r = self.comment(body=body if body is not None else "отозвано sha256:" + SHA,
                         createdAt="2026-12-22T11:30:00Z", id="c-rev")
        r.update(over)
        return r

    def test_revoked_after_acceptance(self):
        self.assertDenied("отозвана", comments=good_comments(SHA) + [self.revoke()])

    def test_revoked_same_time_counts(self):
        r = self.revoke(createdAt="2026-12-22T11:00:00.123Z")
        self.assertDenied("отозвана", comments=good_comments(SHA) + [r])

    def test_revoked_case_insensitive(self):
        r = self.revoke(body="ОТОЗВАНО SHA256:" + SHA.upper())
        self.assertDenied("отозвана", comments=good_comments(SHA) + [r])

    def test_revoked_without_parsable_date_is_unavailable(self):
        r = self.revoke(createdAt="когда-то")
        self.assertUnavailable(comments=good_comments(SHA) + [r])

    def test_revoked_without_date_key_is_unavailable(self):
        r = self.revoke()
        del r["createdAt"]
        self.assertUnavailable(comments=good_comments(SHA) + [r])

    def test_revoked_edited_still_counts(self):
        r = self.revoke(updatedAt="2026-12-22T12:30:00Z")
        self.assertDenied("отозвана", comments=good_comments(SHA) + [r])

    def test_revoked_deleted_still_counts(self):
        r = self.revoke(deletedAt="2026-12-22T11:40:00Z")
        self.assertDenied("отозвана", comments=good_comments(SHA) + [r])

    def test_later_other_hash_comment_by_teamlead_cancels(self):
        r = self.revoke(body="отозвано sha256:" + "cd" * 32)
        self.assertDenied("отозвана", comments=good_comments(SHA) + [r])

    def test_later_comment_without_word_by_teamlead_cancels(self):
        r = self.revoke(body="sha256:" + SHA)
        self.assertDenied("отозвана", comments=good_comments(SHA) + [r])


class SampleTests(_Base):
    def test_has_more_true(self):
        self.assertUnavailable(comments={"comments": good_comments(SHA), "hasMore": True})

    def test_next_cursor_set(self):
        self.assertUnavailable(comments={"comments": good_comments(SHA), "nextCursor": "x"})

    def test_has_more_snake_case(self):
        self.assertUnavailable(comments={"items": good_comments(SHA), "has_more": 1})

    def test_has_more_false_is_fine(self):
        self.assertEqual(self.check_with(comments={"comments": good_comments(SHA),
                                                   "hasMore": False}),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_limit_reached(self):
        filler = [self.comment(id="x%d" % i, authorAgentId=OTHER) for i in range(499)]
        with self.assertRaises(Unavailable) as cm:
            self.check_with(comments=filler + good_comments(SHA))
        self.assertIn("комментариев слишком много", str(cm.exception))

    def test_just_below_limit_ok(self):
        filler = [self.comment(id="x%d" % i, authorAgentId=OTHER) for i in range(498)]
        self.assertEqual(self.check_with(comments=filler + good_comments(SHA)),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_wrapper_without_list_is_unavailable(self):
        self.assertUnavailable(comments={"comments": "много"})
        self.assertUnavailable(comments={"other": good_comments(SHA)})

    def test_comments_not_list_or_dict(self):
        self.assertUnavailable(comments="пусто")


class ShapeTests(_Base):
    def test_issue_not_dict_is_unavailable(self):
        self.assertUnavailable(issue=["HON-42"])
        self.assertUnavailable(issue="HON-42")
        self.assertUnavailable(issue=[])


class HttpErrorTests(_Base):
    def test_http_500(self):
        self.assertUnavailable(status=500)

    def test_http_302_not_followed(self):
        self.assertUnavailable(status=302)

    def test_http_error_exception(self):
        err = urllib.error.HTTPError("u", 403, "forbidden", {}, None)
        self.assertUnavailable(exc=err)

    def test_timeout(self):
        self.assertUnavailable(exc=TimeoutError("timed out"))

    def test_url_error(self):
        self.assertUnavailable(exc=urllib.error.URLError("refused"))

    def test_broken_json(self):
        self.assertUnavailable(raw=b"{not json")

    def test_not_utf8(self):
        self.assertUnavailable(raw=b"\xff\xfe\x00")

    def test_comments_endpoint_error_is_unavailable(self):
        class OnlyIssue(FakePaperclip):
            def __call__(self, req, timeout):
                if "/comments" in req.full_url:
                    raise urllib.error.URLError("down")
                return super().__call__(req, timeout)
        fp = OnlyIssue(issue=good_issue(), comments=good_comments(SHA))
        with self.assertRaises(Unavailable):
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW, **IDS)


class ErrorTextTests(_Base):
    def test_key_not_in_message_on_exception_with_key(self):
        leaked = RuntimeError("Authorization: Bearer " + KEY)
        fp = FakePaperclip(exc=leaked)
        with self.assertRaises(Unavailable) as cm:
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW, **IDS)
        self.assertNotIn(KEY, str(cm.exception))
        self.assertIsNone(cm.exception.__cause__)
        self.assertTrue(cm.exception.__suppress_context__)

    def test_key_not_in_traceback(self):
        fp = FakePaperclip(exc=RuntimeError("Bearer " + KEY))
        try:
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW, **IDS)
        except Refusal as e:
            text = "".join(traceback.format_exception(type(e), e, e.__traceback__))
        else:
            self.fail("ожидался отказ")
        self.assertNotIn(KEY, text)

    def test_key_not_in_body_leak(self):
        fp = FakePaperclip(raw=b"KEY " + KEY.encode() + b" {")
        with self.assertRaises(Unavailable) as cm:
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW, **IDS)
        self.assertNotIn(KEY, str(cm.exception))

    def test_denied_message_has_no_key(self):
        fp = FakePaperclip(issue=good_issue(), comments=[])
        with self.assertRaises(Denied) as cm:
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW, **IDS)
        self.assertNotIn(KEY, str(cm.exception))

    def test_empty_key_refused(self):
        with self.assertRaises(Unavailable):
            Client("")


class ReadKeyTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, text):
        path = os.path.join(self.dir, "k")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_first_word(self):
        self.assertEqual(A.read_key(self.write("  KEYONE other\n")), "KEYONE")

    def test_empty_file(self):
        with self.assertRaises(Unavailable):
            A.read_key(self.write("  \n"))

    def test_missing_file(self):
        with self.assertRaises(Unavailable):
            A.read_key(os.path.join(self.dir, "none"))


class TransportTests(unittest.TestCase):
    def test_no_proxy_from_environment(self):
        env = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
               "all_proxy": "http://127.0.0.1:9"}
        with mock.patch.dict(os.environ, env), \
                mock.patch("urllib.request.getproxies",
                           return_value={"http": "http://127.0.0.1:9"}):
            op = A.build_urlopener()
        # пустой ProxyHandler не регистрирует ни одного прокси-обработчика
        self.assertFalse(any(hasattr(h, "proxy_open") for h in op.handlers))
        self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler)
                             and h.proxies for h in op.handlers))

    def test_redirects_not_followed(self):
        op = A.build_urlopener()
        red = [h for h in op.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
        self.assertEqual(len(red), 1)
        self.assertIsInstance(red[0], A._NoRedirect)
        req = urllib.request.Request(A.BASE + "/api/issues/HON-1")
        self.assertIsNone(red[0].redirect_request(req, None, 302, "Found", {},
                                                  "http://example.invalid/"))

    def test_client_only_has_get(self):
        public = {n for n in dir(Client) if not n.startswith("_")}
        self.assertEqual(public, {"get_issue", "get_comments"})

    def test_constants(self):
        # ID компании и Тимлида в коде не хранятся: они только из config
        self.assertFalse(hasattr(A, "COMPANY_ID"))
        self.assertFalse(hasattr(A, "TEAMLEAD_ID"))
        self.assertEqual(A.BASE, "http://127.0.0.1:3100")


class ExecutorApprovalTests(Base):
    """Приёмка в исполнителе: отказ = 0 POST и фабрика графа не вызвана."""

    def setUp(self):
        super().setUp()
        self.prop, self.h = make_prop([rename()])

    def assertNoGraph(self):
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.posts, 0)

    def test_live_without_approve_refused_before_graph(self):
        with self.assertRaisesRegex(Refusal, "нужна приёмка"):
            self.apply(self.prop, self.h, approve=None)
        self.assertNoGraph()
        self.assertEqual(self.journal.records(), [])

    def test_file_accepted_field_does_not_replace_approval(self):
        prop, h = make_prop([rename()], accepted_by="teamlead")
        self.assertIsNotNone(prop["accepted"])
        with self.assertRaisesRegex(Refusal, "нужна приёмка"):
            self.apply(prop, h, approve=None)
        self.assertNoGraph()

    def test_live_unavailable_refused_no_record(self):
        def down(prop, sha, now):
            raise Unavailable("Paperclip недоступен")
        with self.assertRaisesRegex(Refusal, "недоступен"):
            self.apply(self.prop, self.h, approve=down)
        self.assertNoGraph()
        self.assertEqual(self.journal.records(), [])

    def test_live_denied_without_pending_refused(self):
        with self.assertRaisesRegex(Refusal, "нет комментария"):
            self.apply(self.prop, self.h, approve=approve_denied("нет комментария Тимлида"))
        self.assertNoGraph()
        self.assertEqual(self.journal.records(), [])

    def test_live_approved_records_accepted_by(self):
        self.assertEqual(self.apply(self.prop, self.h, approve=lambda p, s, n: "paperclip:HON-42:c1"), 1)
        done = [r for r in self.journal.records() if r.get("event") == "done"][0]
        self.assertEqual(done["accepted_by"], "paperclip:HON-42:c1")

    def test_approve_receives_file_sha_and_now(self):
        seen = []

        def spy(prop, sha, now):
            seen.append((sha, now))
            return "teamlead"
        self.apply(self.prop, self.h, approve=spy)
        self.assertEqual(seen, [(self.h, NOW)])

    def test_offline_refusal_before_approve(self):
        called = []

        def spy(prop, sha, now):
            called.append(1)
            return "teamlead"
        prop, h = make_prop([{"type": "delete", "object": "ad", "object_id": "1"}])
        with self.assertRaises(Refusal):
            self.apply(prop, h, approve=spy)
        self.assertEqual(called, [])
        self.assertNoGraph()

    def test_dry_run_prints_passed(self):
        self.apply(self.prop, self.h, live=False, approve=approve_ok)
        self.assertIn("приёмка: пройдена (teamlead)", self.lines)
        self.assertEqual(self.meta.posts, 0)

    def test_dry_run_prints_not_passed_and_continues(self):
        self.apply(self.prop, self.h, live=False,
                   approve=approve_denied("нет комментария Тимлида"))
        self.assertIn("приёмка: НЕ пройдена: нет комментария Тимлида", self.lines)
        self.assertTrue(any(line.startswith("план:") for line in self.lines), self.lines)

    def test_dry_run_unavailable_prints_not_passed(self):
        def down(prop, sha, now):
            raise Unavailable("Paperclip недоступен")
        self.apply(self.prop, self.h, live=False, approve=down)
        self.assertIn("приёмка: НЕ пройдена: Paperclip недоступен", self.lines)

    def test_dry_run_without_approve_says_not_checked(self):
        self.apply(self.prop, self.h, live=False, approve=None)
        self.assertIn("приёмка: не проверялась: нет --paperclip-key-file", self.lines)

    def test_dry_run_prints_protected_ids_always(self):
        cfg = self.cfg
        cfg["clients"]["acme"]["protected"] = [{"name": "Demo", "id": "1002"}]
        prop, h = make_prop([rename("1001", "Camp A", "Camp A2")])
        self.apply(prop, h, live=False, cfg=cfg)
        self.assertTrue(any("Demo" in x and "id 1002" in x and "campaign" in x
                            and "Demo Dir" in x for x in self.lines), self.lines)


class OwnerTTY:
    def __init__(self, line, tty=True):
        self.line = line
        self.tty = tty

    def isatty(self):
        return self.tty

    def readline(self):
        return self.line


class TTYStdin(io.StringIO):
    def isatty(self):
        return True


class TTYStdout(io.StringIO):
    def isatty(self):
        return True


class OwnerOkCliTests(CliBase):
    def setUp(self):
        super().setUp()
        cfg = make_cfg(live=True)
        cfg["approvers"] = ["teamlead", "owner"]
        self.write_cfg(cfg)
        self.path = self.write_json("prop.json", cli_prop())
        self.sha = self.sha_of(self.path)

    def run_owner(self, *args, tty=None, stdin_tty=True, stdout_tty=True):
        stdin = TTYStdin() if stdin_tty else io.StringIO()
        out = TTYStdout() if stdout_tty else io.StringIO()
        err = io.StringIO()
        argv = ["--config", self.cfg_path, "--token-file", self.token] + list(args)
        with mock.patch.object(sys, "stdin", stdin), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv, opener=self.opener, now=NOW,
                            paperclip_opener=FakePaperclip(), tty=tty)
        self.stdout, self.stderr = out.getvalue(), err.getvalue()
        return code

    def owner_args(self):
        return ["apply", self.path, "--live", "--hash", self.sha, "--owner-ok"]

    def test_success_records_owner_tty(self):
        code = self.run_owner(*self.owner_args(), tty=OwnerTTY(self.sha + "\n"))
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        with open(os.path.join(self.dir, "data", "journal.jsonl"), encoding="utf-8") as f:
            self.assertIn('"accepted_by": "owner:tty"', f.read())

    def test_not_tty_stdin_refused(self):
        code = self.run_owner(*self.owner_args(), tty=OwnerTTY(self.sha + "\n"),
                              stdin_tty=False)
        self.assertEqual(code, 3)
        self.assertIn("терминал", self.stderr)
        self.assertEqual(self.posts(), [])

    def test_not_tty_stdout_refused(self):
        code = self.run_owner(*self.owner_args(), tty=OwnerTTY(self.sha + "\n"),
                              stdout_tty=False)
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])

    def test_tty_object_not_tty_refused(self):
        code = self.run_owner(*self.owner_args(), tty=OwnerTTY(self.sha + "\n", tty=False))
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])

    def test_wrong_hash_refused(self):
        code = self.run_owner(*self.owner_args(), tty=OwnerTTY("0" * 64 + "\n"))
        self.assertEqual(code, 3)
        self.assertIn("не совпал", self.stderr)
        self.assertEqual(self.posts(), [])

    def test_hash_with_extra_text_refused(self):
        code = self.run_owner(*self.owner_args(), tty=OwnerTTY(self.sha + " \n"))
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])

    def test_without_live_refused(self):
        code = self.run_owner("apply", self.path, "--hash", self.sha, "--owner-ok",
                              tty=OwnerTTY(self.sha + "\n"))
        self.assertEqual(code, 3)
        self.assertIn("--live", self.stderr)
        self.assertEqual(self.posts(), [])

    def test_without_hash_refused(self):
        code = self.run_owner("apply", self.path, "--live", "--owner-ok",
                              tty=OwnerTTY(self.sha + "\n"))
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])

    def test_without_owner_in_approvers_refused(self):
        cfg = make_cfg(live=True)
        self.write_cfg(cfg)
        code = self.run_owner(*self.owner_args(), tty=OwnerTTY(self.sha + "\n"))
        self.assertEqual(code, 3)
        self.assertIn("owner", self.stderr)
        self.assertEqual(self.posts(), [])

    def test_with_paperclip_key_refused(self):
        code = self.run_owner(*self.owner_args(), "--paperclip-key-file", self.key,
                              tty=OwnerTTY(self.sha + "\n"))
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])

    def test_owner_path_does_not_ask_paperclip(self):
        fp = FakePaperclip()
        with mock.patch.object(sys, "stdin", TTYStdin()), \
                contextlib.redirect_stdout(TTYStdout()), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--config", self.cfg_path, "--token-file", self.token]
                            + self.owner_args(), opener=self.opener, now=NOW,
                            paperclip_opener=fp, tty=OwnerTTY(self.sha + "\n"))
        self.assertEqual(code, 0)
        self.assertEqual(fp.requests, [])

    def test_input_not_from_stdin_pipe(self):
        # stdin с готовым хэшем (пайп): не tty, отказ даже при верной строке
        with mock.patch.object(sys, "stdin", io.StringIO(self.sha + "\n")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--config", self.cfg_path, "--token-file", self.token]
                            + self.owner_args(), opener=self.opener, now=NOW,
                            paperclip_opener=FakePaperclip(), tty=OwnerTTY(self.sha + "\n"))
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])


class PaperclipCliTests(CliBase):
    """Путь Paperclip через cli: teamlead в approvers, ключ из файла."""

    def test_teamlead_missing_from_approvers_denies(self):
        cfg = make_cfg(live=True)
        cfg["approvers"] = ["owner"]
        self.write_cfg(cfg)
        path = self.write_json("prop.json", cli_prop())
        sha = self.sha_of(path)
        pc = FakePaperclip(comments=good_comments(sha))
        code = self.run_cli("apply", path, "--paperclip-key-file", self.key, pc=pc)
        self.assertEqual(code, 0)
        self.assertIn("НЕ пройдена", self.stdout)
        self.assertIn("teamlead нет в approvers", self.stdout)
        code = self.run_cli("apply", path, "--live", "--hash", sha,
                            "--paperclip-key-file", self.key, pc=pc)
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])

    def test_dry_run_passes_and_prints_id(self):
        path = self.write_json("prop.json", cli_prop())
        sha = self.sha_of(path)
        pc = FakePaperclip(comments=good_comments(sha))
        self.assertEqual(self.run_cli("apply", path, "--paperclip-key-file", self.key, pc=pc), 0)
        self.assertIn("приёмка: пройдена (paperclip:HON-42:" + COMMENT_ID + ")", self.stdout)
        self.assertEqual(self.posts(), [])
        self.assertNotIn(KEY, self.stdout + self.stderr)

    def test_config_without_paperclip_ids_not_passed(self):
        cfg = make_cfg(live=True)
        del cfg["paperclip_company_id"]
        del cfg["paperclip_teamlead_id"]
        self.write_cfg(cfg)
        path = self.write_json("prop.json", cli_prop())
        sha = self.sha_of(path)
        pc = FakePaperclip(comments=good_comments(sha))
        self.assertEqual(self.run_cli("apply", path, "--paperclip-key-file", self.key, pc=pc), 0)
        self.assertIn("приёмка: НЕ пройдена", self.stdout)
        self.assertEqual(pc.requests, [])
        code = self.run_cli("apply", path, "--live", "--hash", sha,
                            "--paperclip-key-file", self.key, pc=pc)
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])

    def test_missing_key_file_dry_run_not_passed(self):
        path = self.write_json("prop.json", cli_prop())
        code = self.run_cli("apply", path, "--paperclip-key-file",
                            os.path.join(self.dir, "none.key"))
        self.assertEqual(code, 0)
        self.assertIn("приёмка: НЕ пройдена", self.stdout)

    def test_live_without_any_approval_refused(self):
        self.write_cfg(make_cfg(live=True))
        path = self.write_json("prop.json", cli_prop())
        self.assertEqual(self.run_cli("apply", path, "--live", "--hash", self.sha_of(path)), 3)
        self.assertIn("нужна приёмка", self.stderr)
        self.assertEqual(self.posts(), [])

    def test_key_file_unreadable_live_refused(self):
        self.write_cfg(make_cfg(live=True))
        path = self.write_json("prop.json", cli_prop())
        code = self.run_cli("apply", path, "--live", "--hash", self.sha_of(path),
                            "--paperclip-key-file", os.path.join(self.dir, "none.key"))
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])
        self.assertNotIn(KEY, self.stderr)

    def test_paperclip_http_error_live_refused(self):
        self.write_cfg(make_cfg(live=True))
        path = self.write_json("prop.json", cli_prop())
        sha = self.sha_of(path)
        pc = FakePaperclip(comments=good_comments(sha), status=503)
        code = self.run_cli("apply", path, "--live", "--hash", sha,
                            "--paperclip-key-file", self.key, pc=pc)
        self.assertEqual(code, 3)
        self.assertIn("HTTP 503", self.stderr)
        self.assertEqual(self.posts(), [])
        self.assertNotIn(KEY, self.stdout + self.stderr)


class ParamIdsTests(unittest.TestCase):
    """ID компании и Тимлида приходят из config. Нет любого (None, пусто, не строка) = отказ
    до запросов к Paperclip; None никогда не совпадает с отсутствующим полем ответа."""

    def fp(self, issue=None, comments=None):
        return FakePaperclip(issue=good_issue() if issue is None else issue,
                             comments=good_comments(SHA) if comments is None else comments)

    def test_none_company_refused_without_requests(self):
        fp = self.fp()
        with self.assertRaises(Unavailable):
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW,
                    company_id=None, teamlead_id=TEAMLEAD_ID)
        self.assertEqual(fp.requests, [])

    def test_none_teamlead_refused_without_requests(self):
        fp = self.fp()
        with self.assertRaises(Unavailable):
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW,
                    company_id=COMPANY_ID, teamlead_id=None)
        self.assertEqual(fp.requests, [])

    def test_missing_args_refused_without_requests(self):
        fp = self.fp()
        with self.assertRaises(Unavailable):
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW)
        self.assertEqual(fp.requests, [])

    def test_empty_or_non_string_ids_refused(self):
        for bad in ("", None, 0, [], True):
            for pair in ((bad, TEAMLEAD_ID), (COMPANY_ID, bad)):
                with self.subTest(pair=pair):
                    fp = self.fp()
                    with self.assertRaises(Unavailable):
                        A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW,
                                company_id=pair[0], teamlead_id=pair[1])
                    self.assertEqual(fp.requests, [])

    def test_none_not_equal_to_missing_fields(self):
        # ответ без companyId и без authorAgentId: при None в ID раньше совпадал бы
        issue = good_issue()
        del issue["companyId"]
        comments = [dict(c) for c in good_comments(SHA)]
        for c in comments:
            del c["authorAgentId"]
        with self.assertRaises(Unavailable):
            A.evaluate(issue, comments, base_prop(), SHA, NOW)
        with self.assertRaises(Unavailable):
            A.evaluate(issue, comments, base_prop(), SHA, NOW, company_id=None, teamlead_id=None)

    def test_evaluate_without_ids_refused(self):
        with self.assertRaises(Unavailable):
            A.evaluate(good_issue(), good_comments(SHA), base_prop(), SHA, NOW)

    def test_ids_are_really_compared(self):
        fp = self.fp()
        with self.assertRaises(Denied) as cm:
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW,
                    company_id=OTHER, teamlead_id=TEAMLEAD_ID)
        self.assertIn("не из нашей компании", str(cm.exception))
        fp = self.fp()
        with self.assertRaises(Denied) as cm:
            A.check(Client(KEY, opener=fp), base_prop(), SHA, NOW,
                    company_id=COMPANY_ID, teamlead_id=OTHER)
        self.assertIn("нет комментария Тимлида", str(cm.exception))

    def test_good_ids_accept(self):
        who = A.check(Client(KEY, opener=self.fp()), base_prop(), SHA, NOW,
                      company_id=COMPANY_ID, teamlead_id=TEAMLEAD_ID)
        self.assertEqual(who, "paperclip:HON-42:" + COMMENT_ID)


def cli_prop():
    p = base_prop()
    p["client"] = "acme"
    p["account"] = ACC
    p["actions"] = [{"type": "rename", "object": "campaign", "object_id": "1001",
                     "from": "Camp A", "to": "Camp A2"}]
    return p


if __name__ == "__main__":
    unittest.main()
