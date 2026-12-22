"""Браузер: блокировка профиля, навигация по кабинету, чтение страниц. Только чтение и переходы по GET."""
import fcntl
import os
import re
from contextlib import contextmanager
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from .parse import parse_balance, parse_money, parse_row


class BrowserError(Exception):
    """База для ошибок браузера/кабинета."""


class ProfileBusy(BrowserError):
    pass


class ProfileMissing(BrowserError):
    pass


class LoginLost(BrowserError):
    def __init__(self, msg="вход слетел"):
        super().__init__(msg)


class WrongCabinet(BrowserError):
    def __init__(self, msg="не тот кабинет"):
        super().__init__(msg)


class CabinetError(BrowserError):
    pass


@contextmanager
def lock(home):
    """Эксклюзивная блокировка home/tgads.lock. Занята -> ProfileBusy."""
    fh = open(os.path.join(home, "tgads.lock"), "a+")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise ProfileBusy("профиль занят другим процессом") from e
        yield
    finally:
        fh.close()


@contextmanager
def open_context(home, config):
    """Persistent-профиль home/profile. Папки нет -> ProfileMissing (не создаём)."""
    profile = os.path.join(home, "profile")
    if not os.path.isdir(profile):
        raise ProfileMissing("нет папки profile")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(profile, headless=config["headless"])
        try:
            ctx.set_default_timeout(30000)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            yield page
        finally:
            ctx.close()


def _cur_path(page):
    return urlparse(page.url).path


def _settle(page, config=None):
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass


def _open(page, url):
    page.goto(url, wait_until="domcontentloaded")


def _click_cabinet(page, cabinet):
    loc = page.get_by_text(cabinet, exact=True)
    for i in range(loc.count()):
        el = loc.nth(i)
        if el.is_visible():
            el.click()
            try:
                page.wait_for_load_state("domcontentloaded", timeout=30000)
            except Exception:
                pass
            return True
    return False


def _check_cabinet(page, config):
    text = page.evaluate(
        """() => {
            if (!document.body) return '';
            const c = document.body.cloneNode(true);
            c.querySelectorAll('table').forEach(t => t.remove());
            return c.innerText || '';
        }"""
    )
    hay = (page.title() or "") + "\n" + (text or "")
    pattern = re.compile(r"t\.me/" + re.escape(config["cabinet"]) + r"(?![\w+])")
    if not pattern.search(hay):
        raise WrongCabinet()


def goto(page, config, path):
    """Открыть base_url+path с проверкой входа и кабинета. Ошибки: LoginLost, WrongCabinet, CabinetError."""
    base = config["base_url"]
    _open(page, base + path)
    cur = _cur_path(page)
    if cur.startswith("/auth"):
        raise LoginLost()
    if cur.startswith("/choose_account"):
        if not _click_cabinet(page, config["cabinet"]):
            raise WrongCabinet()
        _open(page, base + path)
        cur = _cur_path(page)
        if cur.startswith("/auth"):
            raise LoginLost()
        if cur.startswith("/choose_account"):
            raise WrongCabinet()
    _check_cabinet(page, config)
    cur = _cur_path(page)
    if cur != path:
        raise CabinetError(f"открылся путь {cur} вместо {path}")


def read_table(page, config):
    """На /account: дождаться подгрузки строк прокруткой, разобрать. Вернуть (ads, errors)."""
    pause = config.get("scroll_pause_ms", 1500)
    rows = page.locator("table tbody tr")
    prev = None
    same = 0
    for _ in range(100):
        n = rows.count()
        if n == prev:
            same += 1
        else:
            same = 0
            prev = n
        if same >= 3:
            break
        if n > 0:
            rows.nth(n - 1).scroll_into_view_if_needed()
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(pause)
    else:
        raise CabinetError("таблица объявлений не прогрузилась")

    ads = []
    errors = []
    for i in range(rows.count()):
        tr = rows.nth(i)
        link = tr.locator('a[href*="/account/ad/"]')
        if link.count() == 0:
            continue
        href = link.first.get_attribute("href") or ""
        try:
            ads.append(parse_row(tr.inner_text(), href))
        except ValueError as e:
            errors.append(f"{href}: {e}")
    if not ads:
        raise CabinetError("в таблице нет объявлений")
    return ads, errors


def read_balance(page):
    """Центы баланса 'Budget: €...' со страницы /account (текст body) или None."""
    return parse_balance(page.inner_text("body"))


_BUDGET_RE = re.compile(r"€([\d,]+(?:\.\d+)?)\s*Current budget")


def read_budget(page):
    m = _BUDGET_RE.search(page.inner_text("body"))
    if not m:
        raise CabinetError("на странице бюджета нет «Current budget»")
    cents = parse_money(m.group(1))
    if cents is None:
        raise CabinetError("не разобрана сумма бюджета")
    return cents


def read_active(page):
    """value отмеченного input[name=active] ('1'/'0')."""
    loc = page.locator("input[name=active]:checked")
    if loc.count() != 1:
        raise CabinetError("не найден отмеченный переключатель active")
    value = loc.first.get_attribute("value")
    if value not in ("0", "1"):
        raise CabinetError("неожиданное значение active")
    return value
