"""Фейковый кабинет Telegram Ads на 127.0.0.1 для тестов браузерного слоя.

Режимы (cab.mode): ok, logged_out (редирект на /auth), choose (редирект на /choose_account, там demo_cabinet),
choose_no_cabinet (choose без demo_cabinet), other_cabinet (шапка t.me/othercab), post_ignored (POST не меняет
состояние), post_500 (POST отвечает 500). Все POST пишутся в cab.posts.

Таблица показывает остаток round-то до центов (remaining_cents). Страница бюджета показывает точную
сумму в настоящей разметке с до 5 знаками после точки: budget_micro (единицы 1e-5 €) или budget_text
(произвольная строка, для теста 6 знаков). Остановленное объявление (radio active=0) получает статус "On Hold".
"""
import html
import json
import re
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

CHUNK = 2  # строк при первой отрисовке и на каждую прокрутку


def money(cents):
    return f"€{cents / 100:.2f}"


class FakeCabinet:
    def __init__(self):
        self.mode = "ok"
        self.picked = False
        self.balance_cents = 30000
        self.ads = {}
        self.posts = []
        self.base_url = None
        self._lock = threading.Lock()
        self._server = None

    def add_ad(self, ad_id, name="Demo / 1 / v 1 / all", views=12000, actions=11, cpm_cents=76,
               remaining_cents=200, status="Active", active="1", daily_cents=None, goal="UA",
               date="1 Jan 26 10:00", link="t.me/x", budget_micro=None, budget_text=None):
        self.ads[ad_id] = {
            "name": name, "views": views, "actions": actions, "cpm_cents": cpm_cents,
            "remaining_cents": remaining_cents, "status": status, "active": active,
            "daily_cents": daily_cents, "goal": goal, "date": date, "link": link,
            "budget_micro": remaining_cents * 1000 if budget_micro is None else budget_micro,
            "budget_text": budget_text,
        }

    def start(self):
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.cab = self
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self.base_url

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def _page(title, body):
    return (f"<!doctype html><html><head><title>{html.escape(title)}</title></head>"
            f"<body>{body}</body></html>")


def _header(cab):
    tag = "othercab" if cab.mode == "other_cabinet" else "demo_cabinet"
    return f'<div class="hdr">Budget: {money(cab.balance_cents)}Bikes | t.me/{tag} | Telegram Ads</div>'


def _row_html(ad_id, ad):
    cells = [
        f'<a href="/account/ad/{ad_id}">{html.escape(ad["name"])}</a>',
        html.escape(ad["link"]),
        f'{ad["views"]:,}',
        str(ad["actions"]),
        money(ad["cpm_cents"]),
        money(ad["remaining_cents"]),
    ]
    if ad["daily_cents"] is not None:
        cells.append(money(ad["daily_cents"]))
    cells += [html.escape(ad["goal"]), html.escape(ad["status"]), html.escape(ad["date"])]
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def _account_page(cab):
    rows = [_row_html(i, cab.ads[i]) for i in sorted(cab.ads)]
    initial, pending = rows[:CHUNK], rows[CHUNK:]
    pending_js = json.dumps(pending).replace("</", "<\\/")
    body = (
        _header(cab)
        + "<table><tbody>" + "".join(initial) + "</tbody></table>"
        + '<div style="height:4000px"></div>'
        + "<script>"
        + f"const pending = {pending_js};"
        + "const tbody = document.querySelector('table tbody');"
        + f"function more() {{ for (let i = 0; i < {CHUNK} && pending.length; i++) "
        + "{ tbody.insertAdjacentHTML('beforeend', pending.shift()); } }"
        + "window.addEventListener('scroll', more);"
        + "</script>"
    )
    return _page("Telegram Ads", body)


def _ad_page(cab, ad_id, ad):
    c1 = "checked" if ad["active"] == "1" else ""
    c0 = "checked" if ad["active"] == "0" else ""
    body = (
        _header(cab)
        + f'<form method="post" action="/account/ad/{ad_id}/active">'
        + f'<label><input type="radio" name="active" value="1" style="display:none" {c1}>Active</label>'
        + f'<label><input type="radio" name="active" value="0" style="display:none" {c0}>Stopped</label>'
        + '<button type="submit" class="edit-ad-btn">Save</button>'
        + "</form>"
    )
    return _page("Ad", body)


def _budget_amount_html(ad):
    """Сумма бюджета в разметке кабинета: €<целая><span class=amount-frac>.<дробь></span>."""
    if ad["budget_text"] is not None:
        text = ad["budget_text"]
    else:
        whole, frac = divmod(ad["budget_micro"], 100000)
        text = str(whole) + (f".{frac:05d}".rstrip("0") if frac else "")
    whole, _, frac = text.partition(".")
    frac_html = f'<span class="amount-frac">.{frac}</span>' if frac else ""
    return (
        '<span class="amount-full js-ad_budget"><span class="amount-currency currency-euro">€</span>'
        + whole + frac_html + "</span>"
    )


def _budget_page(cab, ad_id, ad):
    body = (
        _header(cab)
        + f"<div>{_budget_amount_html(ad)}</div><div>Current budget</div>"
        + f'<form method="post" action="/account/ad/{ad_id}/budget">'
        + '<input name="amount" type="text"><button type="submit">Add to budget</button>'
        + "</form>"
    )
    return _page("Budget", body)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body="", headers=None):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location):
        self._send(303, "", {"Location": location})

    def do_GET(self):
        cab = self.server.cab
        path = urlparse(self.path).path
        with cab._lock:
            mode, picked = cab.mode, cab.picked
            if path == "/pick":
                cab.picked = True
        if path == "/pick":
            return self._redirect("/account")
        if path == "/auth":
            return self._send(200, _page("Log in", "<p>Log in</p>"))
        if mode == "logged_out":
            return self._redirect("/auth")
        if path == "/choose_account":
            name = "demo_cabinet" if mode == "choose" else "othercab"
            return self._send(200, _page("Choose", f'<a href="/pick">{name}</a>'))
        if mode in ("choose", "choose_no_cabinet") and not picked:
            return self._redirect("/choose_account")
        if path == "/account":
            return self._send(200, _account_page(cab))
        m = re.fullmatch(r"/account/ad/(\d+)", path)
        if m and int(m.group(1)) in cab.ads:
            ad_id = int(m.group(1))
            return self._send(200, _ad_page(cab, ad_id, cab.ads[ad_id]))
        m = re.fullmatch(r"/account/ad/(\d+)/budget", path)
        if m and int(m.group(1)) in cab.ads:
            ad_id = int(m.group(1))
            return self._send(200, _budget_page(cab, ad_id, cab.ads[ad_id]))
        return self._send(404, "not found")

    def do_POST(self):
        cab = self.server.cab
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        form = {k: v[0] for k, v in parse_qs(raw).items()}
        path = urlparse(self.path).path
        with cab._lock:
            cab.posts.append({"path": path, "form": form})
            mode = cab.mode
            if mode == "post_500":
                code = 500
                location = None
            else:
                code = 303
                location = None
                m = re.fullmatch(r"/account/ad/(\d+)/budget", path)
                m2 = re.fullmatch(r"/account/ad/(\d+)/active", path)
                if m and int(m.group(1)) in cab.ads:
                    ad_id = int(m.group(1))
                    location = f"/account/ad/{ad_id}/budget"
                    if mode != "post_ignored" and "amount" in form:
                        ad = cab.ads[ad_id]
                        ad["remaining_cents"] += int(Decimal(form["amount"]) * 100)
                        ad["budget_micro"] += int(Decimal(form["amount"]) * 100000)
                        ad["budget_text"] = None
                elif m2 and int(m2.group(1)) in cab.ads:
                    ad_id = int(m2.group(1))
                    location = f"/account/ad/{ad_id}"
                    if mode != "post_ignored" and "active" in form:
                        cab.ads[ad_id]["active"] = form["active"]
                        if form["active"] == "0":
                            cab.ads[ad_id]["status"] = "On Hold"
                else:
                    code = 404
        if code == 500:
            return self._send(500, "boom")
        if code == 404 or location is None:
            return self._send(404, "not found")
        return self._redirect(location)
