"""Загрузка и проверка config.json."""
import json
from datetime import datetime

_TOP_INT = (
    "cap_cents", "add_cents", "spend_threshold_cents", "max_price_cents",
    "low_balance_cents", "verify_tolerance_cents",
)
_OPTIONAL_INT = {"settle_ms": 2000, "scroll_pause_ms": 1500}
_TOP_STR = ("base_url", "cabinet", "timezone")
_TOP_BOOL = ("live", "headless")
_AD_INT = ("base_views", "base_actions", "deposited_cents")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _check(cfg):
    if not isinstance(cfg, dict):
        raise ValueError("config: корень должен быть объектом")
    for key in _TOP_INT:
        if not _is_int(cfg.get(key)):
            raise ValueError(f"config: {key} должен быть целым")
    for key, default in _OPTIONAL_INT.items():
        if key in cfg and not _is_int(cfg[key]):
            raise ValueError(f"config: {key} должен быть целым")
        cfg.setdefault(key, default)
    for key in _TOP_STR:
        if not isinstance(cfg.get(key), str):
            raise ValueError(f"config: {key} должен быть строкой")
    for key in _TOP_BOOL:
        if not isinstance(cfg.get(key), bool):
            raise ValueError(f"config: {key} должен быть true/false")
    if "add_only_below_cents" not in cfg:
        raise ValueError("config: нет ключа add_only_below_cents (целое >= 0 или null)")
    below = cfg["add_only_below_cents"]
    if below is not None and (not _is_int(below) or below < 0):
        raise ValueError("config: add_only_below_cents должен быть целым >= 0 или null")
    stale = cfg.get("stale_hours")
    if not isinstance(stale, (int, float)) or isinstance(stale, bool):
        raise ValueError("config: stale_hours должен быть числом")
    observe = cfg.get("observe")
    if not isinstance(observe, list) or not all(_is_int(x) for x in observe):
        raise ValueError("config: observe должен быть списком целых")
    ads = cfg.get("ads")
    if not isinstance(ads, dict):
        raise ValueError("config: ads должен быть объектом")
    for key, ad in ads.items():
        if not (isinstance(key, str) and key.isdigit()):
            raise ValueError(f"config: ключ объявления должен быть строкой-числом: {key!r}")
        if not isinstance(ad, dict):
            raise ValueError(f"config: ad {key} должен быть объектом")
        if not isinstance(ad.get("name"), str):
            raise ValueError(f"config: ad {key}: name должен быть строкой")
        for field in _AD_INT:
            if not _is_int(ad.get(field)):
                raise ValueError(f"config: ad {key}: {field} должен быть целым")
        since = ad.get("money_in_since")
        if since is not None:
            if not isinstance(since, str):
                raise ValueError(f"config: ad {key}: money_in_since должен быть строкой ISO или null")
            try:
                dt = datetime.fromisoformat(since)
            except ValueError as e:
                raise ValueError(f"config: ad {key}: money_in_since не ISO: {since}") from e
            if dt.tzinfo is None:
                raise ValueError(f"config: ad {key}: money_in_since без таймзоны")


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    _check(cfg)
    return cfg
