"""Milestone 3, steps 10 and 11: policies and the audit log viewer.
Policy ids in db/schema.sql: 1 DEFAULT_PER_TRANSFER_LIMIT, 2 DEFAULT_DAILY_LIMIT,
3 LIMIT_RAISE_DELAY_HOURS, 4 NEW_PAYEE_COOLING_HOURS, 5 NEW_PAYEE_COOLING_CAP,
6 WITHDRAWAL_FEE_PERCENT, 7 WITHDRAWAL_FEE_MIN, 8 WITHDRAWAL_FEE_MAX."""
import re
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, logout, request_key_from, scalar, text_of

FEE_MIN, FEE_MAX = 7, 8


def request_policy(client, policy_id, new_value, reason="Card network costs went up"):
    token = csrf_from(client.get("/admin/policies"))
    return client.post("/admin/policies", data={"policy_id": policy_id, "new_value": new_value,
                                                "reason": reason, "csrf_token": token})


def audit_rows(page):
    return re.findall(r'<tr class="audit-row">(.*?)</tr>', page.text, re.S)


def as_user(client, email):
    logout(client)
    login(client, email)
    return client


@pytest.fixture
def meera(client):
    login(client, "admin@example.com")
    return client


# -- step 10: policies -------------------------------------------------------------

def test_the_policies_page_shows_values_with_units(meera):
    page = text_of(meera.get("/admin/policies"))
    assert "DEFAULT_PER_TRANSFER_LIMIT" in page and "₹25,000.00" in page
    assert "WITHDRAWAL_FEE_PERCENT" in page and "0.1%" in page
    assert "LIMIT_RAISE_DELAY_HOURS" in page and "24 hours" in page


def test_an_approved_fee_change_reaches_the_withdraw_preview(meera, root_conn):
    assert request_policy(meera, FEE_MIN, "10").status_code == 303
    assert "Waiting: → 10 , requested by Meera Joshi" in text_of(meera.get("/admin/policies"))
    approval = scalar(root_conn, "SELECT approval_id FROM approval_requests WHERE change_type = 'UPDATE_POLICY'")

    as_user(meera, "analyst@example.com")                # an analyst can't approve it
    token = csrf_from(meera.get("/approvals"))
    assert meera.post(f"/approvals/{approval}", data={"decision": "APPROVE",
                                                      "csrf_token": token}).status_code == 403

    as_user(meera, "admin2@example.com")                 # Arjun can
    token = csrf_from(meera.get("/approvals"))
    meera.post(f"/approvals/{approval}", data={"decision": "APPROVE", "csrf_token": token})
    assert scalar(root_conn, "SELECT policy_value FROM policies WHERE policy_id = %s",
                  (FEE_MIN,)) == Decimal("10.00")

    as_user(meera, "priya@example.com")
    page = meera.get("/withdraw")
    review = meera.post("/withdraw", data={"amount": "1000", "request_key": request_key_from(page),
                                           "csrf_token": csrf_from(page)})
    assert "₹10.00" in review.text and "₹1,010.00" in review.text


@pytest.mark.parametrize("policy_id, value, message", [
    (6, "150", "A percentage can be at most 100."),
    (3, "1.5", "Enter whole hours."),
    (1, "0", "A default limit must be above zero"),
    (FEE_MIN, "30", "be above the maximum fee (₹25.00)."),
    (5, "abc", "Enter a number with at most 2 decimals."),
    (5, "5000", "That is already the value."),
])
def test_an_invalid_policy_value_files_nothing(meera, root_conn, policy_id, value, message):
    response = request_policy(meera, policy_id, value)
    assert response.status_code == 400
    assert message in response.text
    assert scalar(root_conn, "SELECT COUNT(*) FROM approval_requests") == 2


def test_the_maximum_fee_cannot_go_below_the_minimum(meera, root_conn):
    # the default minimum is ₹0.00, so give it one first (directly: this is set-up)
    root_conn.cursor().execute("UPDATE policies SET policy_value = 5 WHERE policy_id = %s", (FEE_MIN,))
    response = request_policy(meera, FEE_MAX, "4")
    assert response.status_code == 400
    assert "be below the minimum fee (₹5.00)." in response.text
    assert scalar(root_conn, "SELECT COUNT(*) FROM approval_requests") == 2


def test_a_policy_change_needs_a_reason(meera, root_conn):
    response = request_policy(meera, FEE_MIN, "10", reason="")
    assert response.status_code == 400 and "Give a reason" in response.text


def test_analysts_cannot_open_policies(client):
    login(client, "analyst@example.com")
    assert client.get("/admin/policies").status_code == 403


# -- step 11: the audit log ---------------------------------------------------------

def test_the_audit_log_names_the_actor(meera):
    rows = audit_rows(meera.get("/admin/audit"))
    assert len(rows) == 3          # the seed: Rohan lowered a limit, Ananya asked for a raise
    assert any("Rohan Mehta" in r and "PER_TRANSFER.current_amount" in r and "2000.00" in r for r in rows)
    assert any("Ananya Iyer" in r and "DAILY.pending_amount" in r for r in rows)


def test_a_review_and_its_freeze_appear_with_the_analyst(meera, root_conn):
    root_conn.cursor().execute("CALL sp_review_alert(4, 3, 'CONFIRMED_FRAUD', 'Not the customer')")
    rows = audit_rows(meera.get("/admin/audit?table=accounts&record=3"))
    assert len(rows) == 1
    assert "Vikram Rao" in rows[0] and "ACTIVE" in rows[0] and "FROZEN" in rows[0]
    alert_rows = audit_rows(meera.get("/admin/audit?table=fraud_alerts&record=4"))
    assert any("CONFIRMED_FRAUD" in r and "Vikram Rao" in r for r in alert_rows)


def test_unknown_filters_are_ignored(meera):
    assert len(audit_rows(meera.get("/admin/audit?table=transfers&record=abc"))) == 3


def test_the_audit_log_pages_by_keyset(meera, root_conn):
    cur = root_conn.cursor()
    for _ in range(60):                                  # 60 more rows, actor: system
        cur.execute("UPDATE users SET is_active = NOT is_active WHERE user_id = 9")
    first = meera.get("/admin/audit")
    assert len(audit_rows(first)) == 50
    older = re.search(r'before=([0-9]+)" rel="next"', first.text).group(1)
    second = meera.get(f"/admin/audit?before={older}")
    assert len(audit_rows(second)) == 13                 # 63 rows in all
    assert ">Newest</a>" in second.text and 'rel="next"' not in second.text
    assert "system" in audit_rows(first)[0]


def test_password_changes_are_logged_without_the_hash(meera, root_conn):
    root_conn.cursor().execute("UPDATE users SET password_hash = 'new-hash' WHERE user_id = 9")
    page = meera.get("/admin/audit?table=users&record=9").text
    assert "(changed)" in page and "new-hash" not in page and "argon2" not in page


def test_analysts_cannot_open_the_audit_log(client):
    login(client, "analyst@example.com")
    assert client.get("/admin/audit").status_code == 403
