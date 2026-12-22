"""Сбор снимка кабинета: только чтение. Пишет snapshots/, history.csv, state.json."""
import csv
import glob
import json
import os

from .browser import LoginLost, WrongCabinet, goto, read_balance, read_table

HISTORY_COLUMNS = [
    "ts", "ad_id", "name", "views", "actions", "cpm_eur",
    "remaining_eur", "daily_eur", "status", "balance_eur",
]


def _eur(cents):
    return "" if cents is None else f"{cents / 100:.2f}"


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _write_snapshot(home, snap, now):
    snap_dir = os.path.join(home, "snapshots")
    os.makedirs(snap_dir, exist_ok=True)
    name = now.strftime("%Y%m%d-%H%M%S-%f") + ".json"
    _atomic_write(os.path.join(snap_dir, name), json.dumps(snap, ensure_ascii=False, indent=1))


def _append_history(home, snap):
    path = os.path.join(home, "history.csv")
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(HISTORY_COLUMNS)
        for ad in snap["ads"]:
            w.writerow([
                snap["ts"], ad["ad_id"], ad["name"], ad["views"], ad["actions"],
                _eur(ad["cpm_cents"]), _eur(ad["remaining_cents"]), _eur(ad["daily_cents"]),
                ad["status"], _eur(snap["balance_cents"]),
            ])


def _write_state(home, ts, ok, error=None):
    state = {"ts": ts, "ok": ok}
    if not ok:
        state["error"] = error
    _atomic_write(os.path.join(home, "state.json"), json.dumps(state, ensure_ascii=False, indent=1))


def _error_text(e):
    if isinstance(e, LoginLost):
        return "вход слетел"
    if isinstance(e, WrongCabinet):
        return "не тот кабинет"
    return str(e) or type(e).__name__


def collect(page, config, home, now):
    """Снимок /account. Ошибки пишутся в state.json и пробрасываются дальше."""
    ts = now.isoformat()
    try:
        goto(page, config, "/account")
        ads, errors = read_table(page, config)
        balance = read_balance(page)
    except Exception as e:
        _write_state(home, ts, False, _error_text(e))
        raise

    snap = {"ts": ts, "balance_cents": balance, "ads": ads, "errors": errors}
    _write_snapshot(home, snap, now)
    _append_history(home, snap)
    _write_state(home, ts, True)
    return snap


def load_snapshots(home):
    out = []
    for path in sorted(glob.glob(os.path.join(home, "snapshots", "*.json"))):
        with open(path, encoding="utf-8") as f:
            out.append(json.load(f))
    return out
