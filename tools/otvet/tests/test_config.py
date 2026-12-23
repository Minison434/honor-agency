import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from otvet import cli
from otvet.config import Refusal, load_config
from otvet.match import TEXT_LIMIT, load_rules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cfg-", dir=os.environ.get("TMPDIR"))
        self.path = os.path.join(self.dir, "config.json")
        self.good = {
            "live": False, "api_version": "v27.0", "token_file": "~/.config/honor-otvet/token",
            "data_dir": "data", "rules_file": "rules.json", "page_id": "100000000000001",
            "ig_user_id": "", "ig_username": "example_agency", "test_only": [],
            "max_per_hour": 20, "max_per_day": 100,
        }

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, raw=None, **changes):
        obj = dict(self.good)
        obj.update(changes)
        text = raw if raw is not None else json.dumps(obj)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        return self.path

    def test_shipped_config_loads(self):
        cfg = load_config(os.path.join(ROOT, "config.example.json"))
        self.assertFalse(cfg.live)
        self.assertEqual(cfg.ig_user_id, "")
        self.assertEqual(cfg.test_only, ())
        self.assertEqual(cfg.max_per_hour, 20)
        self.assertEqual(cfg.max_per_day, 100)

    def test_good_relative_paths_from_config_folder(self):
        cfg = load_config(self.write())
        self.assertEqual(cfg.data_dir, os.path.join(self.dir, "data"))
        self.assertEqual(cfg.rules_file, os.path.join(self.dir, "rules.json"))
        self.assertEqual(cfg.token_file, os.path.expanduser("~/.config/honor-otvet/token"))

    def test_missing_key_refused(self):
        obj = dict(self.good)
        del obj["test_only"]
        with self.assertRaises(Refusal):
            load_config(self.write(raw=json.dumps(obj)))

    def test_extra_key_refused(self):
        with self.assertRaises(Refusal):
            load_config(self.write(graph_base="https://example.invalid"))

    def test_duplicate_key_refused(self):
        raw = '{"live": true, ' + json.dumps(self.good)[1:]  # все ключи есть, live дважды
        with self.assertRaises(Refusal) as cm:
            load_config(self.write(raw=raw))
        self.assertIn("дублирующийся", str(cm.exception))

    def test_wrong_types_refused(self):
        bad = [
            {"live": "yes"}, {"live": 0}, {"api_version": "27"}, {"page_id": "12a"},
            {"ig_user_id": "x1"}, {"test_only": "123"}, {"test_only": ["12", "12"]},
            {"test_only": ["ab"]}, {"max_per_hour": True}, {"max_per_day": -1},
            {"ig_username": ""}, {"data_dir": 5},
        ]
        for changes in bad:
            with self.subTest(changes=changes):
                with self.assertRaises(Refusal):
                    load_config(self.write(**changes))

    def test_not_json_refused(self):
        with self.assertRaises(Refusal):
            load_config(self.write(raw="{not json"))

    def test_check_refuses_empty_ig_user_id(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--config", os.path.join(ROOT, "config.example.json"), "check"])
        self.assertEqual(code, 1)
        self.assertIn("заполните ig_user_id", out.getvalue())

    def test_check_reports_long_analiz_text_and_exits_1(self):
        # копия проекта в tmp, чтобы не трогать настоящие файлы
        root = os.path.join(self.dir, "proj")
        shutil.copytree(os.path.join(ROOT, "texts"), os.path.join(root, "texts"))
        shutil.copy(os.path.join(ROOT, "rules.json"), root)
        with open(os.path.join(root, "texts", "analiz.txt"), "w", encoding="utf-8") as f:
            f.write("я" * 618)  # 1236 байт
        with open(os.path.join(root, "config.json"), "w", encoding="utf-8") as f:
            obj = dict(self.good)
            obj["ig_user_id"] = "5555"
            obj["token_file"] = os.path.join(root, "token")
            json.dump(obj, f)
        with open(os.path.join(root, "token"), "w") as f:
            f.write("TOKEN-X\n")
        os.chmod(os.path.join(root, "token"), 0o600)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--config", os.path.join(root, "config.json"), "check"])
        self.assertEqual(code, 1)
        self.assertIn("текст analiz: 1236 байт, предел 1000", out.getvalue())
        self.assertEqual(TEXT_LIMIT, 1000)


if __name__ == "__main__":
    unittest.main()
