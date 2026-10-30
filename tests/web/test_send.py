"""Step 6: send money to a wallet by account number."""
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, logout, request_key_from, scalar, text_of

# Wallets in db/seed.sql: account_id and account_no
PRIYA, ROHAN = 4, 5
AARAV_NO, PRIYA_NO, ROHAN_NO = "4721093856", "5830461279", "6194827305"


def balance(conn, account_id):
    return scalar(conn, "SELECT balance FROM accounts WHERE account_id = %s", (account_id,))


def send(client, account_no, amount, note="", key=None):
    page = client.get("/send")
    return client.post("/send", data={"account_no": account_no, "amount": amount, "note": note,
                                      "request_key": key or request_key_from(page),
                                      "csrf_token": csrf_from(page)})


@pytest.fixture
def priya(client):
    login(client, "priya@example.com")
    return client


def test_the_form_shows_the_limits_and_the_new_payee_cap(priya):
    page = text_of(priya.get("/send"))
    assert "₹25,000.00 per transfer" in page and "₹50,000.00 in any 24 hours" in page
    assert "at most ₹5,000.00 in their first 24 hours" in page


def test_a_payment_moves_money_and_shows_the_receipt(priya, root_conn):
    response = send(priya, ROHAN_NO, "100", note="Dinner")
    assert response.status_code == 303
    assert balance(root_conn, PRIYA) == Decimal("5545.00")
    assert balance(root_conn, ROHAN) == Decimal("10650.00")
    receipt = priya.get(response.headers["location"]).text
    assert "Payment" in receipt and "Rohan Mehta" in receipt and "Dinner" in receipt
    assert "-₹100.00" in receipt


def test_spaces_in_the_wallet_number_are_ignored(priya):
    assert send(priya, "619 482 7305", "100").status_code == 303


def test_the_same_request_key_pays_once(priya, root_conn):
    page = priya.get("/send")
    data = {"account_no": ROHAN_NO, "amount": "100", "note": "",
            "request_key": request_key_from(page), "csrf_token": csrf_from(page)}
    first, second = priya.post("/send", data=data), priya.post("/send", data=data)
    assert first.headers["location"] == second.headers["location"]
    assert balance(root_conn, PRIYA) == Decimal("5545.00")


# -- the demo's spending controls (docs/SPEC.md section 7, step 3) ---------------

def test_rohans_own_per_transfer_limit(client):
    login(client, "rohan@example.com")
    response = send(client, PRIYA_NO, "2500")
    assert response.status_code == 409
    assert "Above your per-transfer limit of ₹2,000.00" in response.text


def test_kabir_hits_the_new_payee_cap(client, root_conn):
    login(client, "kabir@example.com")                  # he has never paid Rohan
    response = send(client, ROHAN_NO, "6000")
    assert response.status_code == 409
    assert "New recipient: at most ₹5,000.00 in the first 24 hours (₹5,000.00 left)" in response.text
    # he has ₹3,975 (Ananya's ₹12,000 to him is on hold); with ₹2,000 more, up to the cap is fine
    root_conn.cursor().execute("CALL sp_transfer('test-top-up', 1, 7, 2000.00, NULL, @t, @r)")
    assert send(client, ROHAN_NO, "5000").status_code == 303


def test_the_daily_limit_counts_the_last_24_hours(client):
    login(client, "ananya@example.com")      # ₹12,000 sent 20 minutes ago; her raise is pending
    assert send(client, PRIYA_NO, "25000").status_code == 303
    response = send(client, PRIYA_NO, "15000")
    assert response.status_code == 409
    assert "Over your daily limit of ₹50,000.00: ₹13,000.00 left in the last 24 hours" in response.text


def test_not_enough_money(priya, root_conn):
    response = send(priya, ROHAN_NO, "6000")
    assert response.status_code == 409
    assert "Insufficient funds" in response.text
    assert balance(root_conn, PRIYA) == Decimal("5645.00")


def test_a_frozen_receiver_is_refused(priya, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 7)", (ROHAN,))   # Rohan freezes his
    response = send(priya, ROHAN_NO, "100")
    assert response.status_code == 409
    assert "That wallet can&#39;t receive money right now." in response.text


def test_a_frozen_sender_is_refused(priya, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 6)", (PRIYA,))
    response = send(priya, ROHAN_NO, "100")
    assert response.status_code == 403
    assert "Your wallet is frozen. Contact support." in response.text


# -- the receiver and the form ------------------------------------------------------

@pytest.mark.parametrize("account_no, status, message", [
    ("12345", 400, "Enter the 10-digit wallet number."),
    ("9999999999", 404, "No wallet has that account number."),
    ("1000000000", 404, "No wallet has that account number."),     # the SYSTEM account
    ("1000000001", 404, "No wallet has that account number."),     # the FEES account
    (PRIYA_NO, 400, "You can&#39;t send money to your own wallet."),
])
def test_a_bad_receiver_is_refused_before_any_money_moves(priya, root_conn, account_no, status, message):
    response = send(priya, account_no, "100")
    assert response.status_code == status
    assert message in response.text
    assert balance(root_conn, PRIYA) == Decimal("5645.00")


def test_a_note_longer_than_140_characters_is_refused(priya):
    response = send(priya, ROHAN_NO, "100", note="x" * 141)
    assert response.status_code == 400
    assert "Keep the note to 140 characters." in response.text


def test_the_form_keeps_what_was_typed(priya):
    response = send(priya, AARAV_NO, "abc", note="Movie")
    assert f'value="{AARAV_NO}"' in response.text and 'value="Movie"' in response.text


def test_a_note_cannot_inject_html_into_the_receipt(priya):
    response = send(priya, ROHAN_NO, "1", note="<script>alert(1)</script>")
    logout(priya)
    login(priya, "rohan@example.com")        # the receiver reads it
    receipt = priya.get(response.headers["location"]).text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in receipt
    assert "<script>alert(1)</script>" not in receipt
