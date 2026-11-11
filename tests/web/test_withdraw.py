"""Step 5: withdraw, with the fee shown before the customer confirms."""
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, request_key_from, scalar

PRIYA, FEES = 4, 2                     # account ids in db/seed.sql and db/schema.sql
PRIYA_BALANCE = Decimal("5649.00")


def balance(conn, account_id=PRIYA):
    return scalar(conn, "SELECT balance FROM accounts WHERE account_id = %s", (account_id,))


def review(client, amount):
    """Opens the form and submits it: returns (review page, csrf, request key)."""
    page = client.get("/withdraw")
    csrf, key = csrf_from(page), request_key_from(page)
    return client.post("/withdraw", data={"amount": amount, "request_key": key,
                                          "csrf_token": csrf}), csrf, key


def confirm(client, amount, csrf, key):
    return client.post("/withdraw/confirm", data={"amount": amount, "request_key": key,
                                                  "csrf_token": csrf})


def withdraw(client, amount):
    _, csrf, key = review(client, amount)
    return confirm(client, amount, csrf, key)


@pytest.fixture
def priya(client):
    login(client, "priya@example.com")
    return client


def test_the_form_shows_the_balance_and_the_fee_rule(priya):
    page = priya.get("/withdraw").text
    assert "Available: ₹5,649.00" in page
    assert "0.1% of the amount" in page and "at least ₹0.00" in page and "at most ₹25.00" in page


@pytest.mark.parametrize("amount, fee, total", [
    ("1000", "₹1.00", "₹1,001.00"),
    ("2000", "₹2.00", "₹2,002.00"),
    ("4", "₹0.00", "₹4.00"),                # 0.1% rounds to nothing
])
def test_review_shows_the_fee_and_total_and_moves_nothing(priya, root_conn, amount, fee, total):
    page, _, _ = review(priya, amount)
    assert page.status_code == 200
    assert "Confirm withdrawal" in page.text
    assert fee in page.text and total in page.text
    assert balance(root_conn) == PRIYA_BALANCE


def test_confirming_moves_the_amount_plus_the_fee(priya, root_conn):
    fees_before = balance(root_conn, FEES)
    response = withdraw(priya, "1000")
    assert response.status_code == 303
    assert balance(root_conn) == PRIYA_BALANCE - Decimal("1001.00")
    assert balance(root_conn, FEES) == fees_before + 1              # the third ledger line

    receipt = priya.get(response.headers["location"]).text
    assert "Withdrawal to bank" in receipt and "-₹1,001.00" in receipt


@pytest.mark.parametrize("amount, fee", [("1005", "1.01"), ("1004.99", "1.00"), ("3015", "3.02")])
def test_the_preview_matches_the_fee_the_database_charges(priya, root_conn, amount, fee):
    page, csrf, key = review(priya, amount)
    assert f"₹{fee}" in page.text
    confirm(priya, amount, csrf, key)
    charged = scalar(root_conn, "SELECT fee FROM transfers WHERE idempotency_key = %s", (key,))
    assert charged == Decimal(fee)


def test_a_double_click_on_confirm_pays_once(priya, root_conn):
    _, csrf, key = review(priya, "1000")
    first, second = confirm(priya, "1000", csrf, key), confirm(priya, "1000", csrf, key)
    assert first.headers["location"] == second.headers["location"]
    assert balance(root_conn) == PRIYA_BALANCE - Decimal("1001.00")


def test_not_enough_for_the_amount_plus_the_fee(client, root_conn):
    login(client, "kabir@example.com")          # ₹3,994.00; the fee on that is ₹3.99
    response = withdraw(client, "3994")
    assert response.status_code == 409
    assert "Insufficient funds for the amount plus the ₹3.99 fee" in response.text
    assert balance(root_conn, 7) == Decimal("3994.00")


def test_withdrawals_obey_the_per_transfer_limit(client):
    login(client, "rohan@example.com")          # he set ₹2,000 himself
    response = withdraw(client, "2500")
    assert response.status_code == 409
    assert "Above your per-transfer limit of ₹2,000.00" in response.text


def test_a_refused_withdrawal_keeps_the_request_key(client):
    login(client, "rohan@example.com")
    _, csrf, key = review(client, "2500")
    response = confirm(client, "2500", csrf, key)
    assert request_key_from(response) == key


def test_a_frozen_wallet_cannot_withdraw(priya, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 6)", (PRIYA,))
    response = withdraw(priya, "1000")
    assert response.status_code == 403
    assert "Your wallet is frozen. Contact support." in response.text


def test_a_bad_amount_is_caught_at_review(priya):
    page, _, _ = review(priya, "10.005")
    assert page.status_code == 400
    assert "Enter an amount in rupees" in page.text


def test_an_edited_hidden_amount_is_checked_again(priya, root_conn):
    _, csrf, key = review(priya, "1000")
    response = confirm(priya, "-1000", csrf, key)
    assert response.status_code == 400
    assert balance(root_conn) == PRIYA_BALANCE
