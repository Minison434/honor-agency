"""Фикс 467: имена (пустые знаки, похожесть по словам), предполётная проверка ссылок, protected id."""

import copy
import os
import unittest

from metaexec import names as N
from metaexec import preflight as PF
from metaexec.config import load_config

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
U = "?utm_source=a&utm_medium=b&utm_campaign=c"
EXPECT = {"domain": "good.com", "path": "/promo"}


def creative_with_link(link):
    return {"object_story_spec": {"page_id": "1", "link_data": {"link": link}}}


def check(creative, expect=None):
    """Строки «ссылка» и «UTM»: {check: (result, detail)}."""
    rows = PF._check_ad_links({"creative": creative}, dict(expect or EXPECT))
    return {c: (r, d) for c, r, d in rows}


class IgnorableNames(unittest.TestCase):
    def test_bad_chars_for_default_ignorable(self):
        for cp in (0xAD, 0x34F, 0x61C, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180F,
                   0x200B, 0x200F, 0x202A, 0x202E, 0x2060, 0x206F, 0x2800, 0x3164,
                   0xFE00, 0xFE0F, 0xFEFF, 0xFFA0, 0xFFF0, 0xFFF8, 0x1BCA0, 0x1BCA3,
                   0x1D173, 0x1D17A, 0xE0000, 0xE0FFF):
            with self.subTest(cp=hex(cp)):
                self.assertTrue(N.bad_chars("Demo" + chr(cp) + "Dir"))

    def test_bad_chars_keeps_plain_names(self):
        for s in ("Demo Dir", "Демо Дир", "Camp-1_x"):
            with self.subTest(s=s):
                self.assertFalse(N.bad_chars(s))

    def test_norm_removes_ignorable_before_nfkc(self):
        self.assertEqual(N.norm("\u3164"), "")
        self.assertEqual(N.norm("\uffa0"), "")
        self.assertEqual(N.norm("De\u3164mo\uffa0Dir\u034f"), "demodir")
        self.assertEqual(N.norm("A\u115fB\u2800C"), "abc")
        self.assertEqual(N.norm("Demo\u2800Dir"), "demodir")

    def test_norm_keeps_fullwidth_folding(self):
        self.assertEqual(N.norm("Ｄｅｍｏ Dir"), "demo dir")


class SimilarByWords(unittest.TestCase):
    def test_similar_true(self):
        for prot, cand in (("Demo Dir", "Demo Dir"), ("Demo Dir", "Demo  Dir"),
                           ("Demo Dir", "Dem0 Dir"), ("Demo Dir", "Dem0 D1r"),
                           ("Demo Dir", "DemoDir"), ("Demo Dir", "Demo_Dir"),
                           ("Demo Dir", "XX | Demo | Dir 2"),
                           ("Demo Dir", "Dеmо Dіr"), ("Demo Dir", "Ԁemo Dir"),
                           ("Demo Dir", "Demo\u2800Dir"), ("Bravo Demo", "Bravo Demo2"),
                           ("Demo Dir", "demodir2")):
            with self.subTest(prot=prot, cand=cand):
                self.assertTrue(N.similar(prot, cand))

    def test_similar_false(self):
        for prot, cand in (("Demo Dir", "Demo Digital"), ("Demo Dir", "Demo Direct"),
                           ("Demo Dir", "Demo Dr"), ("Demo Dir", "Demo Di"),
                           ("Demo Dir", "Main Dir"), ("Demo Dir", "Demo"),
                           ("Demo Dir", "Mess Alpha Demo Interests"),
                           ("Demo Dir", "Mydemo Dir"),
                           ("Bravo Demo", "Bravo Alpha Demo"),
                           ("Bravo Demo", "Demo Bravo Broad"),
                           ("Bravo Demo", "Traffic Demo")):
            with self.subTest(prot=prot, cand=cand):
                self.assertFalse(N.similar(prot, cand))

    def test_loose_and_levenshtein_removed(self):
        self.assertFalse(hasattr(N, "loose"))
        self.assertFalse(hasattr(N, "_lev"))


class PathSegments(unittest.TestCase):
    def test_dotdot_and_encoded_slash_unchecked(self):
        for link in ("https://good.com/promo/..%2f..%2fother" + U,
                     "https://good.com/promo/../other" + U,
                     "https://good.com/promo/%2e%2e/other" + U,
                     "https://good.com/promo/..%2F..%2Fother" + U,
                     "https://good.com/promo/%2E%2e/x" + U):
            with self.subTest(link=link):
                self.assertEqual(check(creative_with_link(link))["ссылка"][0], "unchecked")

    def test_dotdot_with_bad_domain_is_error(self):
        link = "https://evil.com/promo/../other" + U
        self.assertEqual(check(creative_with_link(link))["ссылка"][0], "error")


class EdgeJunkAroundUrl(unittest.TestCase):
    def _oss(self, value):
        return {"object_story_spec": {"page_id": "1", "web": value,
                                      "link_data": {"link": "https://good.com/promo" + U}}}

    def test_space_before_bad_url_in_unknown_key_is_error(self):
        res = check(self._oss(" https://evil.com/"))["ссылка"]
        self.assertEqual(res[0], "error")
        self.assertIn("evil.com", res[1])

    def test_control_before_url_stays_in_list_not_ok(self):
        link = "\x00https://good.com/promo" + U
        res = check(self._oss(link))["ссылка"]
        self.assertNotEqual(res[0], "ok")
        self.assertIn(link, res[1])

    def test_trailing_junk_after_bad_url_is_error(self):
        res = check(self._oss("https://evil.com/\u200b "))["ссылка"]
        self.assertEqual(res[0], "error")

    def test_uppercase_scheme_is_a_link_and_checked(self):
        res = check(self._oss("HTTPS://evil.com/x"))["ссылка"]
        self.assertEqual(res[0], "error")
        self.assertIn("HTTPS://evil.com/x", res[1])

    def test_uppercase_scheme_good_domain_is_listed(self):
        link = "HTTPS://good.com/promo" + U
        res = check(self._oss(link))["ссылка"]
        self.assertIn(link, res[1])


class PostWithObjectStoryId(unittest.TestCase):
    def test_good_link_with_story_id_unchecked_link_and_utm(self):
        c = creative_with_link("https://good.com/promo" + U)
        c["object_story_id"] = "1_2"
        rows = check(c)
        self.assertEqual(rows["ссылка"][0], "unchecked")
        self.assertEqual(rows["UTM"][0], "unchecked")

    def test_effective_story_id_same(self):
        c = creative_with_link("https://good.com/promo" + U)
        c["effective_object_story_id"] = "1_2"
        rows = check(c)
        self.assertEqual(rows["ссылка"][0], "unchecked")
        self.assertEqual(rows["UTM"][0], "unchecked")

    def test_bad_link_with_story_id_still_error(self):
        c = creative_with_link("https://evil.com/promo" + U)
        c["object_story_id"] = "1_2"
        rows = check(c)
        self.assertEqual(rows["ссылка"][0], "error")

    def test_link_url_does_not_replace_post_link(self):
        c = creative_with_link("https://evil.com/x" + U)
        c["object_story_id"] = "1_2"
        c["link_url"] = "https://good.com/promo" + U
        self.assertEqual(check(c)["ссылка"][0], "error")

    def test_good_link_url_only_with_story_id_is_unchecked(self):
        c = {"object_story_id": "1_2", "link_url": "https://good.com/promo" + U}
        self.assertEqual(check(c)["ссылка"][0], "unchecked")


class EmptyUtm(unittest.TestCase):
    def test_empty_utm_list_is_unchecked(self):
        c = creative_with_link("https://good.com/promo" + U)
        expect = dict(EXPECT, utm=[])
        self.assertEqual(check(c, expect)["UTM"][0], "unchecked")

    def test_default_utm_still_ok(self):
        c = creative_with_link("https://good.com/promo" + U)
        self.assertEqual(check(c)["UTM"][0], "ok")


class ProtectedIdsInConfig(unittest.TestCase):
    def test_config_json_protected_ids(self):
        cfg = load_config(os.path.join(REPO, "config.example.json"))
        prot = cfg["clients"]["stretch"]["protected"]
        self.assertEqual(prot, [{"name": "Main Camp", "id": "900000000000000001"},
                                {"name": "Bravo Main", "id": "900000000000000002"}])


if __name__ == "__main__":
    unittest.main()
