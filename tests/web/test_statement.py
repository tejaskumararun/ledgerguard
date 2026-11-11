"""Step 10: the statement page and its CSV download."""
import csv
import io
import re
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, request_key_from, scalar

ROHAN_NO = "6194827305"


def entry_rows(page):
    return re.findall(r'<tr class="entry">(.*?)</tr>', page.text, re.S)


def csv_rows(response):
    return list(csv.DictReader(io.StringIO(response.text)))


@pytest.fixture
def priya(client):
    login(client, "priya@example.com")
    return client


def test_the_default_statement_covers_the_last_30_days(priya):
    page = priya.get("/statement")
    assert page.status_code == 200
    assert len(entry_rows(page)) == 12           # all of Priya's history in db/seed.sql
    assert "Opening balance ₹0.00 · Closing balance ₹5,649.00" in page.text


def test_the_withdrawal_fee_is_marked(priya):
    atm = next(row for row in entry_rows(priya.get("/statement")) if "ATM cash" in row)
    assert "fee ₹1.00" in atm and "-₹1,001.00" in atm


def test_a_narrower_range_starts_from_the_right_opening_balance(priya, root_conn):
    today = scalar(root_conn, "SELECT CURDATE()")
    start = today - timedelta(days=9)
    page = priya.get(f"/statement?from={start}&to={today}")
    rows = entry_rows(page)
    assert 0 < len(rows) < 12
    opening = scalar(root_conn, "SELECT SUM(le.amount) FROM ledger_entries le "
                                "JOIN transfers t USING (transfer_id) "
                                "WHERE le.account_id = 4 AND t.created_at < %s", (start,))
    assert f"Opening balance ₹{opening:,.2f}" in page.text   # fine below ₹1 lakh
    assert "Closing balance ₹5,649.00" in page.text


def test_reversals_are_marked_and_linked(client, root_conn):
    root_conn.cursor().execute("CALL sp_decide_change(1, 4, 'APPROVE', 'Duplicate', @result_id)")
    original = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = 'seed-vel-4'")
    login(client, "rohan@example.com")
    reversal = next(row for row in entry_rows(client.get("/statement")) if "reversal" in row)
    assert f'href="/transfers/{original}"' in reversal
    assert 'class="num credit">₹300.00' in reversal


@pytest.mark.parametrize("query, message", [
    ("from=2026-13-01", "Enter dates as YYYY-MM-DD."),
    ("from=yesterday", "Enter dates as YYYY-MM-DD."),
    ("from=2026-09-30&to=2026-09-01", "The start date must be on or before the end date."),
])
def test_bad_dates_are_refused(priya, query, message):
    page = priya.get(f"/statement?{query}")
    assert page.status_code == 400
    assert message in page.text


def test_an_empty_range_says_so(priya):
    page = priya.get("/statement?from=2020-01-01&to=2020-01-31")
    assert "No entries between these dates." in page.text


def test_the_csv_has_the_same_rows_with_exact_money(priya):
    response = priya.get("/statement?format=csv")
    assert response.headers["content-type"].startswith("text/csv")
    assert 'attachment; filename="statement-5830461279-' in response.headers["content-disposition"]
    rows = csv_rows(response)
    assert len(rows) == 12
    atm = next(row for row in rows if row["note"] == "ATM cash")
    assert atm["amount"] == "-1001.00" and atm["fee"] == "1.00"
    assert atm["entry_side"] == "DEBIT" and atm["transfer_type"] == "WITHDRAWAL"
    assert Decimal(rows[-1]["running_balance"]) == Decimal("5649.00")


def test_the_csv_cannot_carry_a_spreadsheet_formula(priya):
    page = priya.get("/send")
    priya.post("/send", data={"account_no": ROHAN_NO, "amount": "1", "note": "=HYPERLINK(\"x\")",
                              "request_key": request_key_from(page), "csrf_token": csrf_from(page)})
    rows = csv_rows(priya.get("/statement?format=csv"))
    assert rows[-1]["note"] == "'=HYPERLINK(\"x\")"
    assert rows[-1]["amount"] == "-1.00"         # numbers are left alone
