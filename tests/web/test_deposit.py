"""Step 4: deposits through sp_transfer, request keys and the 303 to the receipt."""
import threading
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, request_key_from, scalar

PRIYA = 4                              # account_id of Priya's wallet in db/seed.sql
PRIYA_BALANCE = Decimal("5645.00")


def balance(conn, account_id=PRIYA):
    return scalar(conn, "SELECT balance FROM accounts WHERE account_id = %s", (account_id,))


def transfers_with_key(conn, key):
    return scalar(conn, "SELECT COUNT(*) FROM transfers WHERE idempotency_key = %s", (key,))


def open_form(client):
    page = client.get("/deposit")
    assert page.status_code == 200
    return csrf_from(page), request_key_from(page)


def deposit(client, amount, key=None, csrf=None):
    form_csrf, form_key = open_form(client)
    return client.post("/deposit", data={"amount": amount,
                                         "request_key": form_key if key is None else key,
                                         "csrf_token": csrf or form_csrf})


@pytest.fixture
def priya(client):
    login(client, "priya@example.com")
    return client


def test_each_form_gets_a_fresh_request_key(priya):
    first, second = open_form(priya)[1], open_form(priya)[1]
    assert len(first) == 32 and first != second


def test_deposit_adds_money_and_lands_on_the_receipt(priya, root_conn):
    response = deposit(priya, "500")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/transfers/")
    assert balance(root_conn) == PRIYA_BALANCE + 500

    receipt = priya.get(response.headers["location"])
    assert receipt.status_code == 200
    assert "Money added" in receipt.text and "₹500.00" in receipt.text
    assert "Your bank" in receipt.text


def test_the_same_request_key_pays_once(priya, root_conn):
    csrf, key = open_form(priya)
    first = priya.post("/deposit", data={"amount": "500", "request_key": key, "csrf_token": csrf})
    second = priya.post("/deposit", data={"amount": "500", "request_key": key, "csrf_token": csrf})
    assert first.headers["location"] == second.headers["location"]
    assert transfers_with_key(root_conn, key) == 1
    assert balance(root_conn) == PRIYA_BALANCE + 500
    assert "already done" in priya.get(second.headers["location"]).text


def test_a_double_click_pays_once(priya, root_conn):
    """Two POSTs with one key at the same moment, like a double-click. Both
    reach sp_transfer; the second waits on the wallet's row lock, then finds
    the key and replays the first transfer."""
    csrf, key = open_form(priya)
    start = threading.Barrier(2)
    locations = []

    def click():
        start.wait()
        response = priya.post("/deposit", data={"amount": "750", "request_key": key,
                                                "csrf_token": csrf})
        locations.append(response.headers.get("location"))

    clicks = [threading.Thread(target=click) for _ in range(2)]
    for thread in clicks:
        thread.start()
    for thread in clicks:
        thread.join()

    assert len(locations) == 2 and locations[0] == locations[1]
    assert transfers_with_key(root_conn, key) == 1
    assert balance(root_conn) == PRIYA_BALANCE + 750


def test_reusing_a_key_for_a_different_amount_is_refused(priya, root_conn):
    csrf, key = open_form(priya)
    priya.post("/deposit", data={"amount": "500", "request_key": key, "csrf_token": csrf})
    response = priya.post("/deposit", data={"amount": "900", "request_key": key, "csrf_token": csrf})
    assert response.status_code == 409
    assert "already used for a different payment" in response.text
    assert balance(root_conn) == PRIYA_BALANCE + 500


@pytest.mark.parametrize("amount, message", [
    ("abc", "Enter an amount in rupees"),
    ("0", "greater than zero"),
    ("10.005", "Enter an amount in rupees"),
    ("100000.01", "The most you can move at once is ₹1,00,000.00."),
])
def test_a_bad_amount_shows_a_field_error_and_moves_nothing(priya, root_conn, amount, message):
    response = deposit(priya, amount)
    assert response.status_code == 400
    assert message in response.text
    assert balance(root_conn) == PRIYA_BALANCE


def test_a_refused_form_keeps_its_request_key(priya):
    csrf, key = open_form(priya)
    response = priya.post("/deposit", data={"amount": "abc", "request_key": key, "csrf_token": csrf})
    assert request_key_from(response) == key


def test_a_missing_request_key_is_refused_by_the_database(priya, root_conn):
    response = deposit(priya, "500", key="")
    assert response.status_code == 400
    assert "This form expired" in response.text
    assert balance(root_conn) == PRIYA_BALANCE


def test_a_frozen_wallet_cannot_add_money(priya, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 6)", (PRIYA,))   # Priya freezes it
    response = deposit(priya, "500")
    assert response.status_code == 409
    assert "Your wallet is frozen, so money can&#39;t be added." in response.text
    assert balance(root_conn) == PRIYA_BALANCE


def test_deposits_ignore_spending_limits(client, root_conn):
    login(client, "rohan@example.com")           # his per-transfer limit is ₹2,000
    assert deposit(client, "10000").status_code == 303


def test_staff_cannot_deposit(client):
    login(client, "analyst@example.com")
    assert client.get("/deposit").status_code == 403
