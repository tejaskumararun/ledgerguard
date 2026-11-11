"""Milestone 3, step 5: the approvals queue and four-eyes decisions.
The seed leaves two requests from Vikram (user 3) waiting:
    #1 REVERSE_TRANSFER  Rohan's duplicate ₹300 dinner payment to Aarav
    #2 UPDATE_RULE       velocity count_threshold 5 -> 4"""
from decimal import Decimal

import pytest

from tests.web.helpers import csrf_from, login, logout, scalar

AARAV, ROHAN, KABIR = 3, 5, 7
REVERSAL, RULE_CHANGE = 1, 2


def decide(client, approval_id, decision, note=""):
    token = csrf_from(client.get("/approvals"))
    return client.post(f"/approvals/{approval_id}",
                       data={"decision": decision, "note": note, "csrf_token": token})


def request_status(conn, approval_id):
    return scalar(conn, "SELECT status FROM approval_requests WHERE approval_id = %s", (approval_id,))


def balance(conn, account_id):
    return scalar(conn, "SELECT balance FROM accounts WHERE account_id = %s", (account_id,))


def velocity_count(conn):
    return scalar(conn, "SELECT count_threshold FROM fraud_rules WHERE rule_code = 'VELOCITY'")


def file_policy_request(conn):
    """Meera (admin, user 1) asks to raise the minimum withdrawal fee to ₹10."""
    cur = conn.cursor()
    cur.execute("SELECT policy_id FROM policies WHERE policy_code = 'WITHDRAWAL_FEE_MIN'")
    (policy_id,) = cur.fetchone()
    cur.execute("CALL sp_request_change(1, 'UPDATE_POLICY', %s, NULL, '10.00', "
                "'Cover card network costs', @a)", (policy_id,))
    cur.execute("SELECT @a")
    (approval_id,) = cur.fetchone()
    return int(approval_id)


def as_user(client, email):
    logout(client)
    login(client, email)
    return client


@pytest.fixture
def vikram(client):
    login(client, "analyst@example.com")
    return client


@pytest.fixture
def sneha(client):
    login(client, "analyst2@example.com")
    return client


# -- the queue ---------------------------------------------------------------------

def test_the_queue_describes_each_request_oldest_first(sneha):
    page = sneha.get("/approvals").text
    assert page.index("#1 Reverse payment") < page.index("#2 Change fraud rule")
    assert "₹300.00 from Rohan Mehta to Aarav Sharma" in page
    assert "count_threshold 5 &rarr; <strong>4</strong>" in page
    assert "Requested by Vikram Rao" in page
    assert page.count('value="APPROVE"') == 2


def test_the_maker_sees_no_buttons_on_their_own_requests(vikram):
    page = vikram.get("/approvals").text
    assert page.count("Your request: waiting for someone else to decide.") == 2
    assert 'value="APPROVE"' not in page and 'value="REJECT"' not in page


@pytest.mark.parametrize("decision", ["APPROVE", "REJECT"])
def test_a_forged_self_decision_is_refused_by_the_database(vikram, root_conn, decision):
    response = decide(vikram, REVERSAL, decision)
    assert response.status_code == 403
    assert "A different person must decide your request." in response.text
    assert request_status(root_conn, REVERSAL) == "PENDING"


# -- approving -----------------------------------------------------------------------

def test_approving_the_reversal_moves_the_money_back(sneha, root_conn):
    rohan_before, aarav_before = balance(root_conn, ROHAN), balance(root_conn, AARAV)
    response = decide(sneha, REVERSAL, "APPROVE", "Confirmed with both customers")
    assert response.status_code == 303
    reversal = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE reverses_transfer_id IS NOT NULL")
    page = sneha.get("/approvals").text
    assert f"The payment was reversed as transfer {reversal}." in page
    assert f'href="/analyst/transfers/{reversal}">View it</a>' in page
    assert balance(root_conn, ROHAN) == rohan_before + 300
    assert balance(root_conn, AARAV) == aarav_before - 300
    assert request_status(root_conn, REVERSAL) == "APPROVED"
    assert scalar(root_conn, "SELECT decided_by FROM approval_requests WHERE approval_id = 1") == 4

    original = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = 'seed-vel-4'")
    assert f'href="/analyst/transfers/{reversal}"' in sneha.get(f"/analyst/transfers/{original}").text


def test_approving_the_rule_change_applies_it(sneha, root_conn):
    decide(sneha, RULE_CHANGE, "APPROVE")
    assert velocity_count(root_conn) == 4
    assert scalar(root_conn, "SELECT actor_user_id FROM audit_log WHERE table_name = 'fraud_rules' "
                             "AND column_name = 'count_threshold'") == 4      # Sneha


def test_the_pending_count_goes_down(sneha):
    decide(sneha, RULE_CHANGE, "APPROVE")
    assert 'Approvals <span class="count">1</span>' in sneha.get("/approvals").text


def test_a_second_decision_is_refused(sneha, root_conn):
    decide(sneha, RULE_CHANGE, "APPROVE")
    as_user(sneha, "admin2@example.com")                 # Arjun clicks a moment later
    response = decide(sneha, RULE_CHANGE, "REJECT")
    assert response.status_code == 409
    assert "Someone already decided this request." in response.text
    assert request_status(root_conn, RULE_CHANGE) == "APPROVED"


def test_rejecting_changes_nothing(sneha, root_conn):
    decide(sneha, RULE_CHANGE, "REJECT", "Too many false alarms at 4")
    assert request_status(root_conn, RULE_CHANGE) == "REJECTED"
    assert velocity_count(root_conn) == 5
    assert "Request #2 rejected. Nothing was changed." in sneha.get("/approvals").text


def test_a_reversal_is_refused_if_the_receiver_spent_the_money(sneha, root_conn):
    # Aarav withdraws ₹1,300 (+ ₹1.30 fee) of the ₹1,381.50 not on hold, leaving ₹80.20
    root_conn.cursor().execute("CALL sp_transfer('test-spend', 3, 1, 1300.00, NULL, @t, @r)")
    response = decide(sneha, REVERSAL, "APPROVE")
    assert response.status_code == 409
    assert ("The receiving wallet holds only ₹80.20 after ₹18,518.50 on hold, "
            "not enough to reverse ₹300.00") in response.text
    assert request_status(root_conn, REVERSAL) == "PENDING"


# -- admin-only changes ------------------------------------------------------------------

def test_an_analyst_cannot_approve_a_policy_change(sneha, root_conn):
    approval = file_policy_request(root_conn)
    page = sneha.get("/approvals").text
    section = page.split(f'id="request-{approval}"')[1]
    assert "Only an admin can approve this." in section and 'value="APPROVE"' not in section

    response = decide(sneha, approval, "APPROVE")        # forged
    assert response.status_code == 403
    assert "Only an admin can approve this change" in response.text
    assert request_status(root_conn, approval) == "PENDING"


def test_a_second_admin_can_approve_a_policy_change(client, root_conn):
    approval = file_policy_request(root_conn)
    login(client, "admin2@example.com")                  # Arjun
    decide(client, approval, "APPROVE")
    assert scalar(root_conn, "SELECT policy_value FROM policies "
                             "WHERE policy_code = 'WITHDRAWAL_FEE_MIN'") == Decimal("10.00")


def test_the_admin_who_asked_cannot_approve_it(client, root_conn):
    approval = file_policy_request(root_conn)
    login(client, "admin@example.com")                   # Meera, the maker
    assert decide(client, approval, "APPROVE").status_code == 403


# -- the demo: freeze, request an unfreeze, a second person approves -----------------

def test_the_unfreeze_needs_two_people(vikram, root_conn):
    token = csrf_from(vikram.get("/analyst/alerts/4"))
    vikram.post("/analyst/alerts/4/review", data={"decision": "CONFIRMED_FRAUD", "csrf_token": token})
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = %s", (AARAV,)) == "FROZEN"

    token = csrf_from(vikram.get(f"/analyst/accounts/{AARAV}"))
    vikram.post("/requests", data={"change_type": "UNFREEZE_WALLET", "target_id": AARAV,
                                   "reason": "Aarav confirmed the withdrawal was his",
                                   "csrf_token": token})
    unfreeze = scalar(root_conn, "SELECT approval_id FROM approval_requests "
                                 "WHERE change_type = 'UNFREEZE_WALLET'")
    assert decide(vikram, unfreeze, "APPROVE").status_code == 403     # can't approve his own

    as_user(vikram, "analyst2@example.com")                            # Sneha
    assert decide(vikram, unfreeze, "APPROVE").status_code == 303
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = %s", (AARAV,)) == "ACTIVE"
    assert scalar(root_conn, "SELECT actor_user_id FROM audit_log WHERE table_name = 'accounts' "
                             "AND record_id = %s AND new_value = 'ACTIVE'", (AARAV,)) == 4
