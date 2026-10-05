"""Milestone 3, step 9: users and roles. Meera (user 1) and Arjun (user 2) are
the admins; Kabir is user 9, a customer."""
import re

import pytest

from tests.web.helpers import csrf_from, login, logout, scalar

KABIR = 9
NEW_STAFF = {"full_name": "Neha Gupta", "email": "neha@example.com", "phone": "9811100011",
             "password": "staff-pass-1", "role": "ANALYST", "reason": "New fraud analyst"}


def post_form(client, path, **data):
    token = csrf_from(client.get("/admin/users"))
    return client.post(path, data={**data, "csrf_token": token})


def flash_on_users_page(client):
    return client.get("/admin/users").text


def user_row(conn, email):
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM users WHERE email = %s", (email,))
    row = cur.fetchone()
    cur.close()
    return row


def as_user(client, email, password="demo1234"):
    logout(client)
    login(client, email, password)
    return client


@pytest.fixture
def meera(client):
    login(client, "admin@example.com")
    return client


def test_the_list_shows_every_user_with_role_and_wallet(meera):
    page = meera.get("/admin/users").text
    assert len(re.findall(r'<tr class="user-row"', page)) == 9
    assert '<a href="/analyst/accounts/4">5830461279</a>' in page          # Priya's wallet
    row = re.search(r'id="user-1">(.*?)</tr>', page, re.S).group(1)
    assert "you" in row and "Disable" not in row                            # no buttons on yourself


# -- creating a staff login ----------------------------------------------------------

def test_a_new_staff_login_starts_as_a_customer_and_waits_for_a_second_admin(meera, root_conn):
    response = post_form(meera, "/admin/users", **NEW_STAFF)
    assert response.status_code == 303
    neha = user_row(root_conn, "neha@example.com")
    assert neha["role"] == "CUSTOMER"
    assert scalar(root_conn, "SELECT COUNT(*) FROM accounts WHERE user_id = %s", (neha["user_id"],)) == 0
    assert scalar(root_conn, "SELECT new_value FROM approval_requests WHERE change_type = 'CHANGE_ROLE' "
                             "AND target_id = %s AND requested_by = 1", (neha["user_id"],)) == "ANALYST"
    page = meera.get("/admin/users").text
    assert "makes them analyst once a second admin approves it" in page
    assert "&rarr; analyst" in page


def test_the_new_analyst_can_work_once_a_second_admin_approves(meera, root_conn):
    post_form(meera, "/admin/users", **NEW_STAFF)
    approval = scalar(root_conn, "SELECT approval_id FROM approval_requests WHERE change_type = 'CHANGE_ROLE'")

    as_user(meera, "neha@example.com", "staff-pass-1")
    assert meera.get("/analyst/alerts").status_code == 403          # not yet

    as_user(meera, "admin2@example.com")                            # Arjun
    token = csrf_from(meera.get("/approvals"))
    meera.post(f"/approvals/{approval}", data={"decision": "APPROVE", "csrf_token": token})

    as_user(meera, "neha@example.com", "staff-pass-1")
    assert meera.get("/analyst/alerts").status_code == 200


def test_a_taken_email_shows_a_field_error_and_files_nothing(meera, root_conn):
    response = post_form(meera, "/admin/users", **{**NEW_STAFF, "email": "priya@example.com"})
    assert response.status_code == 409
    assert "An account with this email already exists." in response.text
    assert scalar(root_conn, "SELECT COUNT(*) FROM approval_requests") == 2


@pytest.mark.parametrize("changes, message", [
    ({"role": "CUSTOMER"}, "Choose analyst or admin."),
    ({"reason": ""}, "Give a reason"),
    ({"password": "short"}, "Use at least 8 characters."),
    ({"phone": "123"}, "Enter a 10-digit phone number."),
])
def test_a_bad_staff_form_inserts_no_user(meera, root_conn, changes, message):
    response = post_form(meera, "/admin/users", **{**NEW_STAFF, **changes})
    assert response.status_code == 400
    assert message in response.text
    assert user_row(root_conn, "neha@example.com") is None


# -- role changes ----------------------------------------------------------------------

def test_requesting_a_role_change(meera, root_conn):
    post_form(meera, f"/admin/users/{KABIR}/role", new_role="ANALYST", reason="Joining the fraud team")
    assert "A second admin must approve the role change." in flash_on_users_page(meera)
    assert scalar(root_conn, "SELECT role FROM users WHERE user_id = %s", (KABIR,)) == "CUSTOMER"

    post_form(meera, f"/admin/users/{KABIR}/role", new_role="ADMIN", reason="Changed my mind")
    assert "already waiting for approval" in flash_on_users_page(meera)
    assert scalar(root_conn, "SELECT COUNT(*) FROM approval_requests WHERE change_type = 'CHANGE_ROLE'") == 1


@pytest.mark.parametrize("user_id, new_role, message", [
    (1, "ANALYST", "You cannot change your own role"),               # from the procedure (5041)
    (KABIR, "CUSTOMER", "Choose a different role"),                    # unchanged (5048)
    (KABIR, "OWNER", "Choose a different role"),                       # unknown (5048)
])
def test_the_procedure_refuses_bad_role_changes(meera, root_conn, user_id, new_role, message):
    post_form(meera, f"/admin/users/{user_id}/role", new_role=new_role, reason="Testing")
    assert message in flash_on_users_page(meera)
    assert scalar(root_conn, "SELECT COUNT(*) FROM approval_requests WHERE change_type = 'CHANGE_ROLE'") == 0


def test_an_approved_promotion_applies_on_the_next_click(client, root_conn):
    login(client, "kabir@example.com")
    assert client.get("/dashboard").status_code == 200
    cur = root_conn.cursor()
    cur.execute("CALL sp_request_change(1, 'CHANGE_ROLE', %s, NULL, 'ANALYST', 'Promotion', @a)", (KABIR,))
    cur.execute("CALL sp_decide_change(@a, 2, 'APPROVE', NULL, @r)")
    # Same session, no new login: current_user reloads the role on every request
    assert client.get("/analyst/alerts").status_code == 200
    assert client.get("/dashboard").status_code == 403


# -- enabling and disabling ------------------------------------------------------------

def test_disabling_a_login_is_immediate_and_audited(meera, root_conn):
    response = post_form(meera, f"/admin/users/{KABIR}/active", active="0")
    assert response.status_code == 303
    assert user_row(root_conn, "kabir@example.com")["is_active"] == 0
    assert scalar(root_conn, "SELECT actor_user_id FROM audit_log WHERE table_name = 'users' "
                             "AND record_id = %s AND column_name = 'is_active'", (KABIR,)) == 1

    logout(meera)
    assert login(meera, "kabir@example.com").status_code == 403
    login(meera, "admin@example.com")
    post_form(meera, f"/admin/users/{KABIR}/active", active="1")
    assert user_row(root_conn, "kabir@example.com")["is_active"] == 1


def test_an_admin_cannot_disable_themselves(meera, root_conn):
    post_form(meera, "/admin/users/1/active", active="0")
    assert "You can&#39;t disable your own login." in flash_on_users_page(meera)
    assert user_row(root_conn, "admin@example.com")["is_active"] == 1


def test_a_bad_active_value_is_refused(meera):
    assert post_form(meera, f"/admin/users/{KABIR}/active", active="yes").status_code == 400


def test_analysts_cannot_manage_users(client, root_conn):
    login(client, "analyst@example.com")
    token = csrf_from(client.get("/analyst/alerts"))
    response = client.post(f"/admin/users/{KABIR}/active", data={"active": "0", "csrf_token": token})
    assert response.status_code == 403
    assert user_row(root_conn, "kabir@example.com")["is_active"] == 1
