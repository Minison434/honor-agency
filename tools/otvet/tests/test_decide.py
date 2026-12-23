import os
import shutil
import tempfile
import unittest
from datetime import timedelta

from fakemeta import OUR_ID, T0, Project
from otvet.engine import Msg, decide
from otvet.match import load_rules


def ago(minutes):
    return T0 - timedelta(minutes=minutes)


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dec-", dir=os.environ.get("TMPDIR"))
        root = os.path.join(self.tmp, "p")
        Project(root)
        self.rules = load_rules(os.path.join(root, "rules.json"), root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def inc(self, mid, t, text):
        return Msg(mid, t, "111", text, False)

    def out(self, mid, t, text="ok"):
        return Msg(mid, t, OUR_ID, text, True)

    def test_our_later_outgoing_blocks_older_incoming(self):
        msgs = [self.inc("m1", ago(10), "аналіз"), self.out("o1", ago(5))]
        self.assertIsNone(decide(msgs, self.rules, T0, True, ago(60)))
        self.assertIsNone(decide(msgs, self.rules, T0, False, None))

    def test_incoming_after_our_reply_is_candidate(self):
        msgs = [self.inc("m1", ago(10), "аналіз"), self.out("o1", ago(8)),
                self.inc("m2", ago(3), "аналіз")]
        hit = decide(msgs, self.rules, T0, True, ago(60))
        self.assertEqual(hit[0].mid, "m2")
        self.assertEqual(hit[1].id, "analiz")

    def test_newer_unclassified_blocks(self):
        msgs = [self.inc("m1", ago(10), "аналіз"), self.inc("m2", ago(5), "привет")]
        self.assertIsNone(decide(msgs, self.rules, T0, True, ago(60)))

    def test_age_23h(self):
        msgs = [self.inc("m1", ago(23 * 60 + 1), "аналіз")]
        self.assertIsNone(decide(msgs, self.rules, T0, True, ago(60 * 30)))
        msgs = [self.inc("m1", ago(22 * 60 + 59), "аналіз")]
        self.assertIsNotNone(decide(msgs, self.rules, T0, True, ago(60 * 30)))

    def test_enable_moment_strictly_greater(self):
        msgs = [self.inc("m1", ago(10), "аналіз")]
        self.assertIsNone(decide(msgs, self.rules, T0, True, ago(10)))
        self.assertIsNotNone(decide(msgs, self.rules, T0, True, ago(11)))


if __name__ == "__main__":
    unittest.main()
