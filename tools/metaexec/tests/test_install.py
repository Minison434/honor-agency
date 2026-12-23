import json
import os
import re
import unittest

from metaexec import proposal as P
from metaexec.errors import Refusal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(ROOT, "INSTALL.md")
BLOCK = re.compile(r"```json\n(.*?)```", re.S)


class InstallExampleTests(unittest.TestCase):
    def proposal_blocks(self):
        with open(INSTALL, encoding="utf-8") as f:
            text = f.read()
        blocks = [json.loads(b) for b in BLOCK.findall(text)]
        return [b for b in blocks if isinstance(b, dict) and "actions" in b]

    def test_example_validates(self):
        blocks = self.proposal_blocks()
        self.assertTrue(blocks, "в INSTALL.md нет примера предложения")
        for prop in blocks:
            with self.subTest(id=prop.get("id")):
                P.validate_proposal(prop)

    def test_example_is_rename_of_adset(self):
        prop = self.proposal_blocks()[0]
        self.assertEqual([a["type"] for a in prop["actions"]], ["rename"])
        self.assertEqual(prop["actions"][0]["object"], "adset")

    def test_forbidden_types_described(self):
        with open(INSTALL, encoding="utf-8") as f:
            text = f.read()
        for word in P.FORBIDDEN_TYPES:
            with self.subTest(word=word):
                self.assertIn(word, text)

    def test_all_action_types_listed(self):
        with open(INSTALL, encoding="utf-8") as f:
            text = f.read()
        for typ in P.ACTION_KEYS:
            with self.subTest(typ=typ):
                self.assertIn("`{}`".format(typ), text)

    def test_commands_exist_in_cli(self):
        from metaexec.cli import build_parser
        with open(INSTALL, encoding="utf-8") as f:
            text = f.read()
        parser = build_parser()
        names = set(parser._subparsers._group_actions[0].choices)
        self.assertEqual(names, {"journal-init", "journal-repair", "apply", "rollback", "resolve", "preflight", "sverka", "manual", "queue", "replace", "auto-queue", "alerts", "alert-close", "guard", "guard-status",
                         "alert-test", "spend-units"})
        for name in names:
            with self.subTest(cmd=name):
                self.assertIn(name, text)

    def test_example_is_not_refused_by_schema_on_bad_key(self):
        prop = dict(self.proposal_blocks()[0], extra=1)
        with self.assertRaises(Refusal):
            P.validate_proposal(prop)


if __name__ == "__main__":
    unittest.main()
