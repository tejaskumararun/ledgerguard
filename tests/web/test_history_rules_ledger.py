"""Milestone 3, steps 6 to 8: approval history, the fraud rules page and the
ledger health check. Rule ids in db/schema.sql: VELOCITY 1, AMOUNT_SPIKE 2,
NEW_PAYEE_LARGE 3, BALANCE_DRAIN 4."""
import re
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, logout, scalar, text_of

VELOCITY, SPIKE, BALANCE_DRAIN = 1, 2, 4


def decide(client, approval_id, decision, note=""):
    token = csrf_from(client.get("/approvals"))
    return client.post(f"/approvals/{approval_id}",
                       data={"decision": decision, "note": note, "csrf_token": token})


def request_rule(client, rule_id, field, new_value, reason="Fewer false alarms"):
    token = csrf_from(client.get("/analyst/rules"))
    return client.post("/analyst/rules", data={"rule_id": rule_id, "field": field,
                                               "new_value": new_value, "reason": reason,
                                               "csrf_token": token})


def request_count(conn):
    return scalar(conn, "SELECT COUNT(*) FROM approval_requests")


@pytest.fixture
def sneha(client):
    login(client, "analyst2@example.com")
    return client


# -- step 6: history ---------------------------------------------------------------

def test_the_history_starts_empty(sneha):
    assert "No decided requests yet." in sneha.get("/approvals/history").text


def test_the_history_shows_maker_checker_and_note_newest_first(sneha, root_conn):
    decide(sneha, 1, "APPROVE", "Both customers confirmed")
    decide(sneha, 2, "REJECT", "Too strict")
    page = sneha.get("/approvals/history").text
    rows = re.findall(r'<tr class="decided">(.*?)</tr>', page, re.S)
    assert len(rows) == 2
    assert "#2" in rows[0] and "Rejected" in rows[0] and "Too strict" in rows[0]
    assert "#1" in rows[1] and "Approved" in rows[1] and "Both customers confirmed" in rows[1]
    assert "Vikram Rao" in rows[1] and "Sneha Kulkarni" in rows[1]
    reversal = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE reverses_transfer_id IS NOT NULL")
    assert f'Reversed by <a href="/analyst/transfers/{reversal}">' in rows[1]


def test_pending_requests_are_not_in_the_history(sneha):
    decide(sneha, 2, "APPROVE")
    page = sneha.get("/approvals/history").text
    assert len(re.findall(r'<tr class="decided">', page)) == 1


# -- step 7: rules -----------------------------------------------------------------

def test_the_rules_page_shows_thresholds_and_waiting_changes(sneha):
    page = text_of(sneha.get("/analyst/rules"))
    assert "Velocity" in page and "Balance drain" in page
    assert "Count threshold 5 Window (minutes) 10" in page
    assert "Amount threshold (₹) ₹5,000.00 Factor 0.90" in page            # balance drain
    assert "Waiting: Count threshold → 4" in page and "requested by Vikram Rao" in page


def test_a_rule_change_becomes_a_request_and_applies_when_approved(sneha, root_conn):
    response = request_rule(sneha, BALANCE_DRAIN, "factor", "0.85")
    assert response.status_code == 303
    row = root_conn.cursor(dictionary=True)
    row.execute("SELECT * FROM approval_requests WHERE approval_id = 3")
    request = row.fetchone()
    assert (request["change_type"], request["target_id"], request["field_name"],
            request["new_value"], request["requested_by"]) == ("UPDATE_RULE", 4, "factor", "0.85", 4)
    assert scalar(root_conn, "SELECT factor FROM fraud_rules WHERE rule_id = 4") == Decimal("0.90")

    logout(sneha)
    login(sneha, "analyst@example.com")                 # Vikram approves Sneha's request
    decide(sneha, 3, "APPROVE")
    assert scalar(root_conn, "SELECT factor FROM fraud_rules WHERE rule_id = 4") == Decimal("0.85")


def test_a_rule_can_be_switched_off(sneha, root_conn):
    assert request_rule(sneha, VELOCITY, "is_active", "0").status_code == 303
    assert request_count(root_conn) == 3


@pytest.mark.parametrize("rule_id, field, value, message", [
    (BALANCE_DRAIN, "factor", "1.5", "Enter a factor above 0 and at most 1."),
    (SPIKE, "factor", "0", "Enter a factor above 0 and at most 9999.99."),
    (VELOCITY, "count_threshold", "0", "Enter a whole number from 1 to 1,000,000."),
    (VELOCITY, "window_minutes", "abc", "Enter a whole number from 1 to 525,600."),
    (VELOCITY, "severity", "CRITICAL", "Choose LOW, MEDIUM or HIGH."),
    (VELOCITY, "amount_threshold", "100", "This rule doesn&#39;t use that setting."),
    (VELOCITY, "description", "x", "This rule doesn&#39;t use that setting."),
    (BALANCE_DRAIN, "amount_threshold", "5000.123", "Enter a number with at most 2 decimals."),
])
def test_an_invalid_value_shows_a_field_error_and_files_nothing(sneha, root_conn, rule_id, field,
                                                                value, message):
    response = request_rule(sneha, rule_id, field, value)
    assert response.status_code == 400
    assert message in response.text
    assert request_count(root_conn) == 2                # only the seed's two


def test_a_rule_change_needs_a_reason(sneha, root_conn):
    response = request_rule(sneha, VELOCITY, "count_threshold", "4", reason=" ")
    assert response.status_code == 400
    assert "Give a reason" in response.text
    assert request_count(root_conn) == 2


def test_an_unknown_rule_is_not_found(sneha):
    assert request_rule(sneha, 99, "severity", "LOW").status_code == 404


# -- step 8: ledger check ------------------------------------------------------------

def test_the_ledger_check_passes_on_the_demo_data(sneha):
    page = sneha.get("/analyst/ledger-check").text
    assert "Every check passes" in page
    assert page.count(">PASS<") == 5


def test_the_ledger_check_catches_a_tampered_balance(sneha, root_conn):
    # Demo step 9: change Priya's cached balance by hand, outside sp_transfer
    root_conn.cursor().execute("UPDATE accounts SET balance = balance + 500 WHERE account_id = 4")
    page = sneha.get("/analyst/ledger-check").text
    assert "At least one check failed" in page
    row = next(r for r in re.findall(r'<tr class="check">(.*?)</tr>', page, re.S)
               if "cached balance" in r)
    assert ">FAIL<" in row and '<td class="num">1</td>' in row
    assert page.count(">PASS<") == 4


def test_customers_cannot_run_the_ledger_check(client):
    login(client, "priya@example.com")
    assert client.get("/analyst/ledger-check").status_code == 403
