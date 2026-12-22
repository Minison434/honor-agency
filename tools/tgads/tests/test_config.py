"""config.json: add_only_below_cents обязателен (целое >= 0 или null)."""
import json
import os

import pytest

from tgads.config import load_config
from tests.helpers import make_config

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _write(tmp_path, cfg):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    return str(p)


def test_missing_key_is_error(tmp_path):
    cfg = make_config()
    cfg.pop("add_only_below_cents")
    with pytest.raises(ValueError, match="add_only_below_cents"):
        load_config(_write(tmp_path, cfg))


@pytest.mark.parametrize("value", [200, 0, None])
def test_valid_values(tmp_path, value):
    cfg = make_config(add_only_below_cents=value)
    assert load_config(_write(tmp_path, cfg))["add_only_below_cents"] == value


@pytest.mark.parametrize("value", [-1, "200", True, 2.5, []])
def test_invalid_values(tmp_path, value):
    cfg = make_config(add_only_below_cents=value)
    with pytest.raises(ValueError, match="add_only_below_cents"):
        load_config(_write(tmp_path, cfg))


def test_example_config_loads():
    cfg = load_config(os.path.join(REPO, "config.example.json"))
    assert cfg["add_only_below_cents"] == 100
    assert cfg["live"] is False
