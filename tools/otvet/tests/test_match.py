import json
import os
import shutil
import tempfile
import unittest

from otvet.config import Refusal
from otvet.match import classify, load_rules, normalize

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="rules-", dir=os.environ.get("TMPDIR"))
        os.makedirs(os.path.join(self.dir, "texts"))
        for n in ("analiz", "limit", "guide"):
            with open(os.path.join(self.dir, "texts", n + ".txt"), "w", encoding="utf-8") as f:
                f.write("текст " + n + "\n")
        self.rules_path = os.path.join(self.dir, "rules.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def rule(self, rid, enabled=True, words=None, max_words=4, wants=False, tf=None):
        return {"id": rid, "enabled": enabled, "words": words or [rid + "w"],
                "max_words": max_words, "text_file": tf or "texts/" + rid + ".txt",
                "wants_list": wants}

    def write(self, rules, skip=("не", "ні", "нет", "без")):
        with open(self.rules_path, "w", encoding="utf-8") as f:
            json.dump({"skip_words": list(skip), "rules": rules}, f, ensure_ascii=False)

    def load(self):
        return load_rules(self.rules_path, self.dir)

    def standard(self):
        self.write([
            self.rule("analiz", words=["аналіз", "анализ", "analiz"]),
            self.rule("limit", enabled=False, words=["ліміт", "лимит", "limit"]),
            self.rule("guide", enabled=True, words=["гайд", "guide"], wants=True),
        ])
        return self.load()

    def test_normalize_casefold_yo_yi_emoji(self):
        self.assertEqual(normalize("Аналіз!!! 🔥"), ["аналіз"])
        self.assertEqual(normalize("ЁЖИК Йод"), ["еж" + "и" + "к", "иод"])
        self.assertEqual(normalize("ANALIZ, analiz"), ["analiz", "analiz"])
        self.assertEqual(normalize(""), [])
        self.assertEqual(normalize(None), [])

    def test_classify_match(self):
        r = self.standard()
        self.assertEqual(classify("Аналіз", r).id, "analiz")
        self.assertIsNone(classify("хочу анализ сейчас пожалуйста пж", r))  # 6 слов > max_words
        self.assertEqual(classify("анализ пожалуйста", r).id, "analiz")

    def test_max_words_respected(self):
        r = self.standard()
        self.assertIsNone(classify("аналіз а б в г", r))
        self.assertEqual(classify("аналіз а б в", r).id, "analiz")

    def test_disabled_rule_never_answers(self):
        r = self.standard()
        self.assertIsNone(classify("ліміт", r))

    def test_two_rules_match_including_disabled_gives_none(self):
        r = self.standard()
        self.assertIsNone(classify("аналіз ліміт", r))

    def test_skip_word_blocks(self):
        r = self.standard()
        self.assertIsNone(classify("аналіз не", r))
        self.assertIsNone(classify("аналіз, без", r))

    def test_empty_text_none(self):
        r = self.standard()
        self.assertIsNone(classify("", r))
        self.assertIsNone(classify("🔥🔥", r))

    def test_guide_enabled_rule_classified(self):
        r = self.standard()
        self.assertEqual(classify("гайд", r).id, "guide")

    def test_duplicate_id_refused(self):
        self.write([self.rule("analiz", words=["a1"]), self.rule("analiz", words=["a2"])])
        with self.assertRaises(Refusal):
            self.load()

    def test_bad_id_refused(self):
        self.write([self.rule("Analiz", words=["a1"])])
        with self.assertRaises(Refusal):
            self.load()

    def test_extra_rule_key_refused(self):
        r = self.rule("analiz")
        r["extra"] = 1
        self.write([r])
        with self.assertRaises(Refusal):
            self.load()

    def test_word_shared_by_two_rules_refused(self):
        self.write([self.rule("analiz", words=["same"]), self.rule("limit", words=["same"])])
        with self.assertRaises(Refusal):
            self.load()

    def test_enabled_rule_missing_text_refused(self):
        self.write([self.rule("analiz", tf="texts/none.txt")])
        with self.assertRaises(Refusal):
            self.load()

    def test_enabled_long_text_reported(self):
        with open(os.path.join(self.dir, "texts", "analiz.txt"), "w", encoding="utf-8") as f:
            f.write("я" * 600)  # 1200 байт UTF-8
        self.write([self.rule("analiz", words=["a1"])])
        r = self.load()
        self.assertEqual(r.problems, ("текст analiz: 1200 байт, предел 1000",))

    def test_disabled_long_text_not_checked(self):
        with open(os.path.join(self.dir, "texts", "limit.txt"), "w", encoding="utf-8") as f:
            f.write("я" * 600)
        self.write([self.rule("analiz", words=["a1"]),
                    self.rule("limit", enabled=False, words=["l1"])])
        self.assertEqual(self.load().problems, ())

    def test_shipped_rules_fit_limit(self):
        os.makedirs(os.path.join(self.dir, "shipped"))
        shutil.copytree(os.path.join(ROOT, "texts"), os.path.join(self.dir, "shipped", "texts"))
        shutil.copy(os.path.join(ROOT, "rules.json"), os.path.join(self.dir, "shipped", "rules.json"))
        r = load_rules(os.path.join(self.dir, "shipped", "rules.json"), os.path.join(self.dir, "shipped"))
        self.assertEqual(r.problems, ())
        self.assertEqual([x.id for x in r.rules], ["analiz", "limit", "guide"])


if __name__ == "__main__":
    unittest.main()
