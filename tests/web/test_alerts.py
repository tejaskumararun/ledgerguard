"""Milestone 3, steps 2 and 3: the alert queue, the alert page and review,
and milestone 5: reviewing a payment on hold releases or stops it.
The seed raises one alert per rule, plus a second spike (db/seed.sql):
    1 VELOCITY         MEDIUM  Rohan,  46 minutes ago
    2 AMOUNT_SPIKE     MEDIUM  Priya,  30 minutes ago
    3 NEW_PAYEE_LARGE  HIGH    Ananya, 20 minutes ago   payment on hold
    4 BALANCE_DRAIN    HIGH    Aarav,  10 minutes ago   withdrawal on hold
    5 AMOUNT_SPIKE     MEDIUM  Rohan,   4 minutes ago   payment on hold (with 6)
    6 REPEATED_ALERTS  HIGH    Rohan,   4 minutes ago"""
import re
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, logout, request_key_from, scalar

AARAV, PRIYA_NO = 3, "5830461279"


def alert_id(conn, rule_code):
    return scalar(conn, "SELECT a.alert_id FROM fraud_alerts a JOIN fraud_rules r USING (rule_id) "
                        "WHERE r.rule_code = %s ORDER BY a.alert_id LIMIT 1", (rule_code,))


def queue_rows(page):
    return re.findall(r'<tr class="alert-row">(.*?)</tr>', page.text, re.S)


def review(client, alert, decision, note="", **extra):
    token = csrf_from(client.get(f"/analyst/alerts/{alert}"))
    return client.post(f"/analyst/alerts/{alert}/review",
                       data={"decision": decision, "note": note, "csrf_token": token, **extra})


@pytest.fixture
def vikram(client):
    login(client, "analyst@example.com")
    return client


# -- step 2: the queue -----------------------------------------------------------

def test_the_queue_puts_high_first_then_oldest_first(vikram):
    rows = queue_rows(vikram.get("/analyst/alerts"))
    order = [next(name for name in ("New payee, large amount", "Balance drain", "Repeated alerts",
                                    "Velocity", "Amount spike") if name in row) for row in rows]
    assert order == ["New payee, large amount", "Balance drain", "Repeated alerts",
                     "Velocity", "Amount spike", "Amount spike"]


def test_the_queue_marks_payments_on_hold(vikram):
    rows = queue_rows(vikram.get("/analyst/alerts"))
    held = [row for row in rows if 'class="held">on hold' in row]
    assert len(held) == 4                    # alerts 3, 4, 5 and 6 are on held transfers


def test_the_queue_shows_rupees_not_rs(vikram):
    page = vikram.get("/analyst/alerts").text
    assert "First payment to this recipient: ₹12,000.00" in page
    assert "Rs " not in page


def test_filters(vikram):
    assert len(queue_rows(vikram.get("/analyst/alerts?rule=VELOCITY"))) == 1
    assert "No alerts match." in vikram.get("/analyst/alerts?status=CONFIRMED_FRAUD").text
    assert len(queue_rows(vikram.get("/analyst/alerts?status=bogus&rule=bogus"))) == 6


def test_reviewed_alerts_move_below_open_ones(vikram, root_conn):
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    root_conn.cursor().execute("CALL sp_review_alert(%s, 4, 'FALSE_ALARM', NULL)", (drain,))
    rows = queue_rows(vikram.get("/analyst/alerts"))
    assert "Balance drain" in rows[-1] and "False alarm" in rows[-1]


# -- step 3: one alert -------------------------------------------------------------

def test_the_alert_page_shows_the_transfer_and_the_sender(vikram, root_conn):
    page = vikram.get(f"/analyst/alerts/{alert_id(root_conn, 'BALANCE_DRAIN')}").text
    assert "Takes 93% of the balance of ₹19,900.00" in page
    assert "Aarav Sharma · 4721093856" in page and "₹18,500.00 plus ₹18.50 fee" in page
    assert "On hold: no money has moved." in page
    assert "balance ₹19,900.00 (₹18,518.50 on hold)" in page
    assert len(re.findall(r'<tr class="entry', page)) == 7      # Aarav's history: the held one has no lines
    assert "Confirm fraud (stops this payment and freezes Aarav Sharma" in page
    assert "(releases this payment: the money moves now)" in page
    assert "Request reversal" not in page                       # nothing has moved to reverse


def test_other_alerts_on_the_same_wallet_are_listed(vikram, root_conn):
    # Priya withdraws ₹5,100 of her ₹5,649: a balance drain, and with her spike
    # half an hour ago, repeated alerts too. Both are HIGH, so it is held.
    root_conn.cursor().execute("CALL sp_transfer('test-drain', 4, 1, 5100.00, NULL, @t, @r)")
    page = vikram.get(f"/analyst/alerts/{alert_id(root_conn, 'AMOUNT_SPIKE')}").text
    assert len(re.findall(r'<tr class="other-alert">', page)) == 2
    others = page.split("Other alerts on this wallet")[1]
    assert "Balance drain" in others and "Repeated alerts" in others


def test_confirming_fraud_freezes_the_sender(vikram, root_conn):
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    response = review(vikram, drain, "CONFIRMED_FRAUD", "Customer says it was not them")
    assert response.status_code == 303
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = %s", (AARAV,)) == "FROZEN"

    page = vikram.get(f"/analyst/alerts/{drain}").text
    assert "Confirmed as fraud. The payment is stopped and the sender&#39;s wallet is now frozen." in page
    assert "Confirmed fraud</strong>, by Vikram Rao" in page
    assert "FROZEN" in page and 'name="decision"' not in page    # no second review form
    assert "Stopped: fraud was confirmed" in page
    # the withdrawal never went through: Aarav keeps his money
    assert scalar(root_conn, "SELECT balance FROM accounts WHERE account_id = %s", (AARAV,)) == 19900


def test_the_freeze_and_the_review_are_audited_with_the_analyst_as_actor(vikram, root_conn):
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    review(vikram, drain, "CONFIRMED_FRAUD")
    actors = scalar(root_conn,
                    "SELECT GROUP_CONCAT(DISTINCT actor_user_id) FROM audit_log "
                    "WHERE (table_name = 'fraud_alerts' AND record_id = %s) "
                    "   OR (table_name = 'accounts' AND record_id = %s AND column_name = 'status')",
                    (drain, AARAV))
    assert actors == "3"                                         # Vikram, for every row


def test_the_frozen_customer_cannot_pay(vikram, root_conn):
    review(vikram, alert_id(root_conn, "BALANCE_DRAIN"), "CONFIRMED_FRAUD")
    logout(vikram)
    login(vikram, "aarav@example.com")
    page = vikram.get("/send")
    refused = vikram.post("/send", data={"account_no": PRIYA_NO, "amount": "100",
                                         "request_key": request_key_from(page),
                                         "csrf_token": csrf_from(page)})
    assert "Your wallet is frozen. Contact support." in refused.text


def test_a_false_alarm_leaves_the_wallet_active(vikram, root_conn):
    review(vikram, alert_id(root_conn, "BALANCE_DRAIN"), "FALSE_ALARM", "Known customer")
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = %s", (AARAV,)) == "ACTIVE"


def test_a_false_alarm_releases_a_held_payment(vikram, root_conn):
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    review(vikram, drain, "FALSE_ALARM", "Called the customer")
    page = vikram.get(f"/analyst/alerts/{drain}").text
    assert "Marked as a false alarm. The payment is released: the money has moved." in page
    assert "On hold" not in page
    # ₹19,900 less the ₹18,500 withdrawal and its ₹18.50 fee
    assert scalar(root_conn, "SELECT balance FROM accounts WHERE account_id = %s", (AARAV,)) == Decimal("1381.50")


def test_a_payment_with_two_alerts_is_released_by_the_second_false_alarm(vikram, root_conn):
    rohan = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = 'seed-repeat-1'")
    repeated, spike = 6, 5                                       # both on Rohan's ₹2,000 payment
    review(vikram, repeated, "FALSE_ALARM")
    page = vikram.get(f"/analyst/alerts/{repeated}").text
    assert "The payment stays on hold until its other alerts are reviewed." in page
    assert "(releases this payment: the money moves now)" in vikram.get(f"/analyst/alerts/{spike}").text
    review(vikram, spike, "FALSE_ALARM")
    assert "The payment is released" in vikram.get(f"/analyst/alerts/{spike}").text
    assert scalar(root_conn, "SELECT status FROM v_transfer_details WHERE transfer_id = %s",
                  (rohan,)) == "COMPLETED"


def test_a_release_is_refused_while_the_wallet_is_frozen(vikram, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 3)", (AARAV,))
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    response = review(vikram, drain, "FALSE_ALARM")
    assert response.status_code == 409
    assert "This payment stays on hold while a wallet is frozen" in response.text
    assert scalar(root_conn, "SELECT status FROM fraud_alerts WHERE alert_id = %s", (drain,)) == "OPEN"


def test_a_second_review_is_refused(vikram, root_conn):
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    review(vikram, drain, "FALSE_ALARM")
    response = review(vikram, drain, "CONFIRMED_FRAUD")       # e.g. Sneha, a moment too late
    assert response.status_code == 409
    assert "Someone already reviewed this alert." in response.text
    assert scalar(root_conn, "SELECT status FROM fraud_alerts WHERE alert_id = %s", (drain,)) == "FALSE_ALARM"


def test_the_reviewer_comes_from_the_session_not_the_form(vikram, root_conn):
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    review(vikram, drain, "FALSE_ALARM", reviewer_id="4", reviewed_by="4")   # forged fields
    assert scalar(root_conn, "SELECT reviewed_by FROM fraud_alerts WHERE alert_id = %s", (drain,)) == 3


@pytest.mark.parametrize("decision, note, status, message", [
    ("", "", 400, "Choose Confirm fraud or False alarm."),                  # from the procedure (5023)
    ("DELETE", "", 400, "Choose Confirm fraud or False alarm."),
    ("FALSE_ALARM", "x" * 256, 400, "Keep the note to 255 characters."),
])
def test_a_bad_review_is_refused_and_changes_nothing(vikram, root_conn, decision, note, status, message):
    drain = alert_id(root_conn, "BALANCE_DRAIN")
    response = review(vikram, drain, decision, note)
    assert response.status_code == status
    assert message in response.text
    assert scalar(root_conn, "SELECT status FROM fraud_alerts WHERE alert_id = %s", (drain,)) == "OPEN"


def test_a_missing_alert_is_not_found(vikram):
    assert vikram.get("/analyst/alerts/999999").status_code == 404
    assert vikram.get("/analyst/alerts/abc").status_code == 404
