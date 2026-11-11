"""Milestone 5: payments held for review, as customers see them. In the seed,
Ananya's ₹12,000 to Kabir and Aarav's ₹18,500 withdrawal are on hold, and so
is Rohan's ₹2,000 to Aarav (db/seed.sql)."""
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, logout, request_key_from, scalar, text_of
from tests.web.test_withdraw import withdraw

AARAV, PRIYA, KABIR = 3, 4, 7
PRIYA_NO = "5830461279"


def transfer_id(conn, key):
    return scalar(conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = %s", (key,))


def balance(conn, account_id):
    return scalar(conn, "SELECT balance FROM accounts WHERE account_id = %s", (account_id,))


def release(conn, rule_code):
    """An analyst (Vikram, user 3) clears every open alert of that rule."""
    cur = conn.cursor()
    cur.execute("SELECT a.alert_id FROM fraud_alerts a JOIN fraud_rules r USING (rule_id) "
                "WHERE r.rule_code = %s AND a.status = 'OPEN'", (rule_code,))
    for (alert_id,) in cur.fetchall():
        cur.execute("CALL sp_review_alert(%s, 3, 'FALSE_ALARM', NULL)", (alert_id,))
    cur.close()


@pytest.fixture
def ananya(client):
    login(client, "ananya@example.com")
    return client


def test_the_dashboard_shows_what_is_available_and_what_is_on_hold(ananya):
    page = text_of(ananya.get("/dashboard"))
    assert "₹34,900.00 Available. Balance ₹46,900.00, of which ₹12,000.00 is on hold." in page
    assert "On hold for review" in page and "To Kabir Singh" in page


def test_the_withdraw_form_shows_the_available_amount(ananya):
    assert "Available: ₹34,900.00 (₹12,000.00 on hold)." in text_of(ananya.get("/withdraw"))


def test_the_senders_receipt_says_the_payment_is_on_hold(ananya, root_conn):
    page = text_of(ananya.get(f"/transfers/{transfer_id(root_conn, 'seed-newpayee-1')}"))
    assert "On hold: our team is checking this payment." in page
    assert "Total taken from your wallet" not in page


def test_the_receiver_cannot_see_a_payment_on_hold(client, root_conn):
    payment = transfer_id(root_conn, "seed-newpayee-1")
    login(client, "kabir@example.com")
    assert client.get(f"/transfers/{payment}").status_code == 404
    assert "Ananya" not in client.get("/dashboard").text

    release(root_conn, "NEW_PAYEE_LARGE")             # a false alarm: the money moves
    assert client.get(f"/transfers/{payment}").status_code == 200
    assert "From Ananya Iyer" in text_of(client.get("/dashboard"))
    assert balance(root_conn, KABIR) == Decimal("15994.00")


def test_a_withdrawal_that_trips_a_high_rule_is_held(client, root_conn):
    login(client, "priya@example.com")                # ₹5,100 of her ₹5,649: a balance drain
    response = withdraw(client, "5100")
    assert response.status_code == 303
    receipt = text_of(client.get(response.headers["location"]))
    assert "This payment is on hold while our team checks it." in receipt     # the flash
    assert "On hold: our team is checking this payment." in receipt
    assert "Total reserved ₹5,105.10" in receipt
    assert balance(root_conn, PRIYA) == Decimal("5649.00")                    # nothing moved
    assert "₹543.90 Available." in text_of(client.get("/dashboard"))


def test_money_on_hold_cannot_be_spent_again(client):
    login(client, "aarav@example.com")                # ₹1,381.50 of his ₹19,900 is free
    page = client.get("/send")
    response = client.post("/send", data={"account_no": PRIYA_NO, "amount": "1400", "note": "",
                                          "request_key": request_key_from(page),
                                          "csrf_token": csrf_from(page)})
    assert response.status_code == 409
    assert "Insufficient funds (₹18,518.50 is on hold)" in response.text


def test_a_stopped_payment_says_so_and_frees_the_money(client, root_conn):
    cur = root_conn.cursor()
    cur.execute("SELECT alert_id FROM fraud_alerts a JOIN fraud_rules r USING (rule_id) "
                "WHERE r.rule_code = 'NEW_PAYEE_LARGE'")
    (alert_id,) = cur.fetchone()
    cur.execute("CALL sp_review_alert(%s, 3, 'CONFIRMED_FRAUD', NULL)", (alert_id,))
    cur.close()
    login(client, "ananya@example.com")
    page = text_of(client.get(f"/transfers/{transfer_id(root_conn, 'seed-newpayee-1')}"))
    assert "Stopped: our team did not allow this payment. No money left your wallet." in page
    assert "₹46,900.00" in text_of(client.get("/dashboard"))       # all of it available again
    logout(client)
    login(client, "kabir@example.com")
    assert client.get(f"/transfers/{transfer_id(root_conn, 'seed-newpayee-1')}").status_code == 404


def test_the_rules_page_offers_the_fifth_rule(client):
    login(client, "analyst@example.com")
    page = text_of(client.get("/analyst/rules"))
    assert "Repeated alerts" in page and "Window (minutes)" in page
