"""Step 8: customers change their own limits through sp_set_limit."""
import pytest

from tests.web.helpers import csrf_from, login, request_key_from, scalar, text_of

ROHAN_NO = "6194827305"


def set_limit(client, limit_type, amount):
    token = csrf_from(client.get("/limits"))
    return client.post("/limits", data={"limit_type": limit_type, "amount": amount,
                                        "csrf_token": token})


def effective(conn, account_id, limit_type):
    return scalar(conn, "SELECT effective_amount FROM v_effective_limits "
                        "WHERE account_id = %s AND limit_type = %s", (account_id, limit_type))


@pytest.fixture
def priya(client):
    login(client, "priya@example.com")
    return client


def test_the_page_shows_both_limits_and_the_raise_delay(priya):
    page = text_of(priya.get("/limits"))
    assert "₹25,000.00" in page and "₹50,000.00" in page
    assert "Raising one waits 24 hours" in page


def test_lowering_applies_at_once(priya, root_conn):
    response = set_limit(priya, "PER_TRANSFER", "1000")
    assert response.status_code == 303
    assert "Your per-transfer limit is now ₹1,000.00." in priya.get("/limits").text
    assert effective(root_conn, 4, "PER_TRANSFER") == 1000

    page = priya.get("/send")                    # and sp_transfer enforces it straight away
    refused = priya.post("/send", data={"account_no": ROHAN_NO, "amount": "1500",
                                        "request_key": request_key_from(page),
                                        "csrf_token": csrf_from(page)})
    assert "Above your per-transfer limit of ₹1,000.00" in refused.text


def test_a_raise_waits_and_says_when(priya, root_conn):
    set_limit(priya, "DAILY", "80000")
    page = priya.get("/limits").text
    assert "Your daily limit will rise to ₹80,000.00 on" in page
    assert effective(root_conn, 4, "DAILY") == 50000      # still the old limit
    assert "Raising to ₹80,000.00 from" in priya.get("/dashboard").text


def test_lowering_cancels_a_pending_raise(client, root_conn):
    login(client, "ananya@example.com")            # her raise to ₹1,00,000 is pending
    set_limit(client, "DAILY", "40000")
    assert "Your daily limit is now ₹40,000.00." in client.get("/limits").text
    assert "Raising to" not in client.get("/dashboard").text


def test_a_limit_change_is_audited_with_the_customer_as_actor(priya, root_conn):
    set_limit(priya, "PER_TRANSFER", "1000")
    assert scalar(root_conn, "SELECT actor_user_id FROM audit_log "
                             "WHERE table_name = 'wallet_limits' AND record_id = 4 "
                             "ORDER BY audit_id DESC LIMIT 1") == 6


@pytest.mark.parametrize("limit_type, amount, message", [
    ("MONTHLY", "1000", "Choose the per-transfer or the daily limit."),
    ("DAILY", "0", "Enter an amount greater than zero."),
    ("DAILY", "abc", "Enter an amount in rupees"),
    ("DAILY", "10000000.01", "A limit can be at most ₹1,00,00,000.00."),
])
def test_a_bad_limit_shows_a_field_error(priya, root_conn, limit_type, amount, message):
    response = set_limit(priya, limit_type, amount)
    assert response.status_code == 400
    assert message in response.text
    assert effective(root_conn, 4, "DAILY") == 50000
