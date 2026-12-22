import pytest

from tgads.parse import parse_balance, parse_int, parse_money, parse_row

ROW1 = "Demo / 1 / v 1 / all\nt.me/+demoInvite0001\n12,000\n5\n€0.76\n€5.98\n€5.98\nUA, 9 locations\n1 topic\nActive\n1 Jan 26 10:00"
HREF1 = "/account/ad/47"
ROW2 = "VL| Demo/ 4/ v1/ кофе\nt.me/+demoInvite0002\n20,000\n5\n€0.80\n€0.00\nUA, Testville\n2 chats\nStopped\n2 Feb 26 13:00"
HREF2 = "/account/ad/24"


@pytest.mark.parametrize("text,cents", [
    ("€1,234.56", 123456),
    ("€0.00", 0),
    ("€5.98", 598),
    ("€5", 500),
    ("€0.7", 70),
    ("1,000.00", 100000),
])
def test_parse_money_ok(text, cents):
    assert parse_money(text) == cents


@pytest.mark.parametrize("text", ["", "–", "abc", None, "€", "€1.234567", "€1.", "-€1.00", "NaN"])
def test_parse_money_garbage(text):
    assert parse_money(text) is None


def test_parse_money_no_float_drift():
    assert parse_money("€0.29") == 29
    assert parse_money("€19.99") == 1999


def test_parse_int():
    assert parse_int("12,000") == 12000
    assert parse_int("0") == 0
    assert parse_int("–") is None
    assert parse_int("") is None
    assert parse_int(None) is None
    assert parse_int("12a") is None


def test_parse_balance():
    assert parse_balance("Budget: €1,234.50 left") == 123450
    assert parse_balance("Budget:  €  30.00") == 3000
    assert parse_balance("no balance here") is None
    assert parse_balance("") is None


def test_parse_row_with_daily_budget_tabs():
    text = ROW1.replace("\n", "\t")
    r = parse_row(text, HREF1)
    assert r == {
        "ad_id": 47,
        "name": "Demo / 1 / v 1 / all",
        "link": "t.me/+demoInvite0001",
        "views": 12000,
        "actions": 5,
        "cpm_cents": 76,
        "remaining_cents": 598,
        "daily_cents": 598,
        "goal": "UA, 9 locations / 1 topic",
        "status": "Active",
        "date": "1 Jan 26 10:00",
    }


def test_parse_row_with_newlines_and_daily_budget():
    r = parse_row(ROW1, HREF1)
    assert r["daily_cents"] == 598
    assert r["goal"] == "UA, 9 locations / 1 topic"
    assert r["status"] == "Active"


def test_parse_row_without_daily_budget_empty_cell():
    # пустая ячейка дневного бюджета: \t\t подряд, как пустой токен
    text = ROW2.replace("\n", "\t").replace("€0.00\tUA", "€0.00\t\tUA")
    r = parse_row(text, HREF2)
    assert r["ad_id"] == 24
    assert r["views"] == 20000
    assert r["remaining_cents"] == 0
    assert r["daily_cents"] is None
    assert r["goal"] == "UA, Testville / 2 chats"
    assert r["status"] == "Stopped"


def test_parse_row_without_daily_budget_newlines():
    r = parse_row(ROW2, HREF2)
    assert r["daily_cents"] is None
    assert r["remaining_cents"] == 0
    assert r["cpm_cents"] == 80
    assert r["goal"] == "UA, Testville / 2 chats"


def test_parse_row_declined():
    text = ROW1.replace("Active", "Declined")
    r = parse_row(text, HREF1)
    assert r["status"] == "Declined"


def test_parse_row_no_goal():
    text = "Name\nt.me/x\n10\n1\n€0.50\n€2.00\nActive\n1 Jan 26 00:00"
    r = parse_row(text, HREF1)
    assert r["goal"] == ""
    assert r["daily_cents"] is None


def test_parse_row_on_hold_status():
    text = ROW1.replace("Active", "On Hold")
    assert parse_row(text, HREF1)["status"] == "On Hold"


def test_parse_row_in_review_status():
    text = ROW1.replace("Active", "In Review")
    assert parse_row(text, HREF1)["status"] == "In Review"


def test_parse_row_no_id_in_href():
    with pytest.raises(ValueError):
        parse_row(ROW1, "/account/campaign/47")


def test_parse_row_empty_href():
    with pytest.raises(ValueError):
        parse_row(ROW1, None)


def test_parse_row_no_status():
    text = "Name\nt.me/x\n10\n1\n€0.50\n€2.00\nUA\n1 Jan 26 00:00"
    with pytest.raises(ValueError):
        parse_row(text, HREF1)


def test_parse_row_too_few_tokens():
    with pytest.raises(ValueError):
        parse_row("Name\nt.me/x\n10", HREF1)


def test_parse_row_no_date():
    text = "Name\nt.me/x\n10\n1\n€0.50\n€2.00\nActive"
    with pytest.raises(ValueError):
        parse_row(text, HREF1)


@pytest.mark.parametrize("text,cents", [
    ("€4.88432", 488),
    ("€6", 600),
    ("€6.5", 650),
    ("€4.8", 480),
    ("€4.99999", 499),
    ("€1.234", 123),
    ("€0.00001", 0),
])
def test_parse_money_up_to_five_decimals_truncates_down(text, cents):
    assert parse_money(text) == cents


@pytest.mark.parametrize("text", ["€4.123456", "€1.0000001", "€4.88432.1", "€1,2,3.5x"])
def test_parse_money_six_decimals_or_garbage_is_none(text):
    assert parse_money(text) is None


def test_parse_balance_five_decimals_and_six_refused():
    assert parse_balance("Budget: €4.88432 left") == 488
    assert parse_balance("Budget: €6 left") == 600
    assert parse_balance("Budget: €4.123456 left") is None
