"""Пункты 6, 7, 8, 10: приёмка строже (strip, отмена любым поздним комментарием Тимлида),
связь с задачей через description, порядок desc комментариев, journal-repair оборванного хвоста.

Тесты этого фикса. Сети нет: поддельный opener.
"""

import json
import os
import shutil
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from metaexec import approval as A
from metaexec import executor as EX
from metaexec.approval import Client, Denied, Unavailable
from metaexec.errors import Refusal
from metaexec.journal import FILE_NAME, HEAD_NAME, Journal
from tests.fakepaperclip import (COMMENT_ID, COMPANY_ID, TEAMLEAD_ID, FakePaperclip,
                                 accept_comment, good_comments,
                                 good_issue)

SHA = "ab" * 32
KEY = "KEY-678"
OTHER = "00000000-0000-0000-0000-000000000006"
IDS = {"company_id": COMPANY_ID, "teamlead_id": TEAMLEAD_ID}
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
STAMP = "20261222T120000Z"
DESC = "metaexec: acme p1"


def base_prop(**over):
    prop = {"id": "p1", "client": "acme", "account": "act_1", "created": "2026-12-22T10:00:00+00:00",
            "author": "bot", "issue": "HON-42", "accepted": None, "reason": "тест",
            "expected": "тест", "actions": [{"type": "pause", "object": "ad", "object_id": "1"}]}
    prop.update(over)
    return prop


def cmt(body=None, cid="c-x", at="2026-12-22T11:30:00.000Z", **over):
    c = accept_comment(SHA, at=at, cid=cid, body=body if body is not None else "ок")
    c.update(over)
    return c


class _Case(unittest.TestCase):
    def run_check(self, comments=None, issue=None, prop=None, **fp_kwargs):
        issue = good_issue() if issue is None else issue
        comments = good_comments(SHA) if comments is None else comments
        self.fp = FakePaperclip(issue=issue, comments=comments, **fp_kwargs)
        return A.check(Client(KEY, opener=self.fp), prop or base_prop(), SHA, NOW, **IDS)

    def assertDenied(self, part, **kw):
        with self.assertRaises(Denied) as cm:
            self.run_check(**kw)
        self.assertIn(part, str(cm.exception))
        self.assertEqual({m for m, _, _ in self.fp.requests}, {"GET"})

    def assertUnavailable(self, part=None, **kw):
        with self.assertRaises(Unavailable) as cm:
            self.run_check(**kw)
        if part is not None:
            self.assertIn(part, str(cm.exception))


# ---------- пункт 6: приёмка ----------

class AcceptanceTests(_Case):
    def test_other_comment_later_edited_cancels(self):
        # правка позже приёмки = отмена, даже если текст обычный
        late = cmt(body="ок", cid="c-ed", at="2026-12-22T10:30:00.000Z",
                   updatedAt="2026-12-22T11:30:00.000Z")
        self.assertDenied("отозвана", comments=good_comments(SHA) + [late])

    def test_other_comment_deleted_later_cancels(self):
        late = cmt(body="ок", cid="c-del", at="2026-12-22T11:30:00.000Z",
                   deletedAt="2026-12-22T11:40:00.000Z")
        self.assertDenied("отозвана", comments=good_comments(SHA) + [late])

    def test_other_comment_same_time_cancels(self):
        same = cmt(body="что-то", cid="c-same", at="2026-12-22T11:00:00.123Z")
        self.assertDenied("отозвана", comments=good_comments(SHA) + [same])

    def test_other_comment_without_updated_at_cancels(self):
        # ТЗ молчит про updatedAt у чужих комментариев: непонятно = отмена (консервативно)
        odd = cmt(body="ок", cid="c-odd", at="2026-12-22T10:30:00.000Z")
        del odd["updatedAt"]
        self.assertDenied("отозвана", comments=good_comments(SHA) + [odd])

    def test_exact_repeat_later_does_not_cancel_and_is_chosen(self):
        rep = cmt(body="принято sha256:" + SHA, cid="c-rep", at="2026-12-22T11:30:00.000Z")
        self.assertEqual(self.run_check(comments=good_comments(SHA) + [rep]),
                         "paperclip:HON-42:c-rep")

    def test_exact_repeat_with_spaces_is_repeat(self):
        rep = cmt(body="  принято sha256:" + SHA + "\n", cid="c-rep2",
                  at="2026-12-22T11:30:00.000Z")
        self.assertEqual(self.run_check(comments=good_comments(SHA) + [rep]),
                         "paperclip:HON-42:c-rep2")

    def test_other_issue_comment_does_not_cancel(self):
        other = cmt(body="ок", cid="c-oi", at="2026-12-22T11:30:00.000Z",
                    issueId="00000000-0000-0000-0000-000000000007")
        self.assertEqual(self.run_check(comments=good_comments(SHA) + [other]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_non_teamlead_later_comment_does_not_cancel(self):
        other = cmt(body="ок", cid="c-nt", at="2026-12-22T11:30:00.000Z", authorAgentId=OTHER)
        self.assertEqual(self.run_check(comments=good_comments(SHA) + [other]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_older_comment_untouched_does_not_cancel(self):
        old = cmt(body="ок", cid="c-old", at="2026-12-22T10:30:00.000Z")
        self.assertEqual(self.run_check(comments=good_comments(SHA) + [old]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_newest_exact_acceptance_is_chosen(self):
        older = accept_comment(SHA, at="2026-12-22T10:50:00.000Z", cid="c-older")
        self.assertEqual(self.run_check(comments=[older] + good_comments(SHA)),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_quote_block_is_not_acceptance(self):
        self.assertDenied("нет комментария",
                          comments=[cmt(body="> принято sha256:" + SHA)])

    def test_code_block_is_not_acceptance(self):
        self.assertDenied("нет комментария",
                          comments=[cmt(body="```\nпринято sha256:" + SHA + "\n```")])

    def test_text_after_marker_is_not_acceptance(self):
        self.assertDenied("нет комментария",
                          comments=[cmt(body="принято sha256:" + SHA + "\nжду")])


# ---------- пункт 7: связь с задачей ----------

class DescriptionTests(_Case):
    def test_description_line_present_ok(self):
        issue = good_issue(description="Задача\r\n  metaexec: acme p1  \r\nещё текст")
        self.assertEqual(self.run_check(issue=issue), "paperclip:HON-42:" + COMMENT_ID)

    def test_description_missing_denied(self):
        issue = good_issue()
        del issue["description"]
        self.assertDenied("description", issue=issue)

    def test_description_none_denied(self):
        self.assertDenied("description", issue=good_issue(description=None))

    def test_description_without_line_denied(self):
        self.assertDenied("description", issue=good_issue(description="metaexec: acme p2"))

    def test_description_line_with_extra_text_denied(self):
        self.assertDenied("description", issue=good_issue(description="x metaexec: acme p1"))

    def test_description_other_client_denied(self):
        self.assertDenied("description", issue=good_issue(description="metaexec: acmee p1"))

    def test_description_not_string_denied(self):
        self.assertDenied("description", issue=good_issue(description=["metaexec: acme p1"]))


# ---------- пункт 8: порядок и полнота комментариев ----------

class OrderTests(_Case):
    def test_url_asks_desc_and_limit_500(self):
        self.run_check()
        self.assertEqual(self.fp.requests[1][1],
                         A.BASE + "/api/issues/HON-42/comments?order=desc&limit=500")

    def test_server_ignores_order_and_cuts_to_100_refused(self):
        # оборачиваю так, чтобы срез по 100 отдал старые первыми (порядок asc)
        fillers = [cmt(body="x", cid="f%d" % i,
                       at="2026-12-22T10:%02d:00.000Z" % (i % 60)) for i in range(150)]
        fillers.sort(key=lambda c: c["createdAt"])
        comments = fillers + good_comments(SHA)
        self.assertUnavailable("не в порядке desc", comments=comments,
                               ignore_order=True, cut=100)

    def test_honest_desc_cut_to_100_newest_revocation_denied(self):
        fillers = [cmt(body="x", cid="f%d" % i, at="2026-12-22T10:00:00.000Z")
                   for i in range(149)]
        rev = cmt(body="отозвано sha256:" + SHA, cid="c-rev", at="2026-12-22T11:30:00.000Z")
        self.assertDenied("отозвана", comments=fillers + good_comments(SHA) + [rev], cut=100)

    def test_honest_desc_cut_drops_old_acceptance_denied(self):
        fillers = [cmt(body="x", cid="f%d" % i, at="2026-12-22T11:%02d:00.000Z" % (i % 60))
                   for i in range(120)]
        self.assertDenied("нет комментария", comments=fillers + good_comments(SHA),
                          cut=100)

    def test_asc_order_list_refused(self):
        old = cmt(body="ок", cid="c-a", at="2026-12-22T10:00:00.000Z")
        self.assertUnavailable("не в порядке desc",
                               comments=[old] + good_comments(SHA), ignore_order=True)

    def test_unparsable_created_at_on_other_comment_refused(self):
        self.assertUnavailable("не в порядке desc",
                               comments=good_comments(SHA) + [cmt(body="ок", createdAt="вчера")])

    def test_equal_created_at_allowed_for_non_teamlead(self):
        same = cmt(body="ок", cid="c-eq", at="2026-12-22T11:00:00.123Z", authorAgentId=OTHER)
        self.assertEqual(self.run_check(comments=good_comments(SHA) + [same]),
                         "paperclip:HON-42:" + COMMENT_ID)

    def test_limit_500_refused_even_with_desc(self):
        fillers = [cmt(body="x", cid="f%d" % i, authorAgentId=OTHER) for i in range(500)]
        self.assertUnavailable("слишком много", comments=fillers)

    def test_fake_honest_desc_sorts(self):
        fp = FakePaperclip(issue=good_issue(), comments=[
            cmt(body="a", cid="a", at="2026-12-22T10:00:00.000Z"),
            cmt(body="b", cid="b", at="2026-12-22T11:30:00.000Z")])
        import urllib.request
        req = urllib.request.Request(A.BASE + "/api/issues/HON-42/comments?order=desc&limit=500")
        body = json.loads(fp(req, 5).read().decode("utf-8"))
        self.assertEqual([c["id"] for c in body], ["b", "a"])


# ---------- пункт 10: journal-repair ----------

class RepairCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data = os.path.join(self.dir, "data")
        self.journal = Journal(self.data)
        self.journal.init()
        self.journal.append({"event": "a", "n": 1})
        self.journal.append({"event": "b", "n": 2})
        self.out_lines = []

    def snap(self):
        out = {}
        for name in os.listdir(self.data):
            if name == "lock":
                continue
            with open(os.path.join(self.data, name), "rb") as f:
                out[name] = f.read()
        return out

    def add_raw(self, raw):
        with open(self.journal.path, "ab") as f:
            f.write(raw)

    def repair(self, reason="разбор"):
        EX.journal_repair(reason, self.journal, NOW, out=self.out_lines.append)


class RepairTailTests(RepairCase):
    def test_torn_tail_cut_and_logged(self):
        self.add_raw(b'{"event": "inte')
        self.repair("разбор: обрыв")
        recs = self.journal.records()
        self.assertEqual([r["event"] for r in recs], ["a", "b", "journal_repair"])
        last = recs[-1]
        self.assertEqual(last["note"], "разбор: обрыв")
        self.assertEqual(last["cut"], '{"event": "inte')
        self.assertEqual(last["cut_kind"], "fragment")
        self.assertIn("os_user", last)
        self.assertIn("sudo_user", last)
        self.assertTrue(any('{"event": "inte' in line for line in self.out_lines))

    def test_tail_cut_head_count_grows_only_by_repair_record(self):
        self.add_raw(b'{"event": "inte')
        self.repair()
        with open(self.journal.head_path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["count"], 3)

    def test_tail_cut_writes_backups_0600_same_bytes(self):
        before = self.snap()
        self.add_raw(b'{"event": "inte')
        self.repair()
        j_bak = os.path.join(self.data, FILE_NAME + ".bak-" + STAMP)
        h_bak = os.path.join(self.data, HEAD_NAME + ".bak-" + STAMP)
        with open(j_bak, "rb") as f:
            self.assertEqual(f.read(), before[FILE_NAME] + b'{"event": "inte')
        with open(h_bak, "rb") as f:
            self.assertEqual(f.read(), before[HEAD_NAME])
        for p in (j_bak, h_bak):
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)

    def test_append_after_cut_keeps_chain(self):
        self.add_raw(b'{"event": "inte')
        self.repair()
        self.journal.append({"event": "c", "n": 3})
        recs = self.journal.records()
        self.assertEqual([r["event"] for r in recs], ["a", "b", "journal_repair", "c"])

    def test_non_utf8_fragment_is_cut_with_replacement(self):
        self.add_raw(b'\xff\xfe{"ev')
        self.repair()
        self.assertEqual(self.journal.records()[-1]["cut"], "\ufffd\ufffd{\"ev")

    def test_fragment_on_empty_journal(self):
        j = Journal(os.path.join(self.dir, "empty"))
        j.init()
        with open(j.path, "ab") as f:
            f.write(b'{"ev')
        EX.journal_repair("разбор", j, NOW, out=self.out_lines.append)
        self.assertEqual([r["event"] for r in j.records()], ["journal_repair"])

    def test_existing_backup_refused_nothing_changes(self):
        before = self.snap()
        self.add_raw(b'{"event": "inte')
        with open(os.path.join(self.data, FILE_NAME + ".bak-" + STAMP), "wb") as f:
            f.write(b"old")
        mid = self.snap()
        with self.assertRaises(Refusal):
            self.repair()
        after = self.snap()
        self.assertEqual(after[FILE_NAME], mid[FILE_NAME])
        self.assertEqual(after[HEAD_NAME], before[HEAD_NAME])


class RepairRefusalTests(RepairCase):
    def assertRefusedUnchanged(self, reason_part=None):
        before = self.snap()
        with self.assertRaises(Refusal) as cm:
            self.repair()
        if reason_part:
            self.assertIn(reason_part, str(cm.exception))
        self.assertEqual(self.snap(), before)

    def test_fragment_plus_extra_whole_line_refused(self):
        self.add_raw((json.dumps({"event": "x", "n": 9}) + "\n").encode("utf-8"))
        self.add_raw(b'{"event": "inte')
        self.assertRefusedUnchanged("ремонт не делаю")

    def test_fragment_plus_two_lines_refused(self):
        self.add_raw(b'{"event": "x"}\n{"event": "y"}\n{"ev')
        self.assertRefusedUnchanged()

    def test_fragment_with_middle_damage_refused(self):
        with open(self.journal.path, "rb") as f:
            data = f.read()
        with open(self.journal.path, "wb") as f:
            f.write(data.replace(b'"n": 1', b'"n": 7'))
        self.add_raw(b'{"event": "inte')
        self.assertRefusedUnchanged("правка")

    def test_fragment_without_head_refused(self):
        os.remove(self.journal.head_path)
        self.add_raw(b'{"event": "inte')
        before = self.snap()
        with self.assertRaises(Refusal):
            self.repair()
        self.assertEqual(self.snap(), before)

    def test_fragment_with_head_count_mismatch_refused(self):
        self.journal.append({"event": "c", "n": 3})
        with open(self.journal.path, "rb") as f:
            data = f.read()
        # режем последнюю целую строку и кладём фрагмент: в файле 2 целых, в head 3
        cut = data.rfind(b"\n", 0, len(data) - 1) + 1
        with open(self.journal.path, "wb") as f:
            f.write(data[:cut] + b'{"ev')
        self.assertRefusedUnchanged("ремонт не делаю")

    def test_fragment_is_not_repaired_when_empty_journal_has_head_count(self):
        j = Journal(os.path.join(self.dir, "e2"))
        j.init()
        j.append({"event": "a"})
        with open(j.path, "wb") as f:
            f.write(b"")
        with self.assertRaises(Refusal):
            EX.journal_repair("разбор", j, NOW, out=self.out_lines.append)


if __name__ == "__main__":
    unittest.main()
