"""Step 2: registration creates a user and a wallet in one transaction."""
import pytest

from app.routers import auth
from tests.web.helpers import csrf_from, scalar

NEW_CUSTOMER = {"full_name": "Isha Verma", "email": "isha@example.com",
                "phone": "9811122233", "password": "secret-pass", "password2": "secret-pass"}


def register(client, **changes):
    data = {**NEW_CUSTOMER, **changes}
    data["csrf_token"] = csrf_from(client.get("/register"))
    return client.post("/register", data=data)


def users_with_email(conn, email):
    return scalar(conn, "SELECT COUNT(*) FROM users WHERE email = %s", (email,))


def test_registration_creates_a_customer_with_an_empty_wallet(client, root_conn):
    response = register(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"

    user_id = scalar(root_conn, "SELECT user_id FROM users WHERE email = 'isha@example.com'")
    assert scalar(root_conn, "SELECT role FROM users WHERE user_id = %s", (user_id,)) == "CUSTOMER"
    cur = root_conn.cursor()
    cur.execute("SELECT account_no, balance, status FROM accounts WHERE user_id = %s", (user_id,))
    account_no, balance, status = cur.fetchone()
    cur.close()
    assert len(account_no) == 10 and account_no[0] in "23456789"
    assert balance == 0
    assert status == "ACTIVE"

    page = client.get("/dashboard")             # logged in straight away
    assert page.status_code == 200
    assert account_no in page.text              # the welcome message names the wallet


def test_new_customer_can_log_in_later(client):
    register(client)
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/dashboard"))})
    token = csrf_from(client.get("/login"))
    response = client.post("/login", data={"email": "isha@example.com",
                                           "password": "secret-pass", "csrf_token": token})
    assert response.headers["location"] == "/dashboard"


def test_email_is_stored_in_lower_case(client, root_conn):
    register(client, email="  Isha@Example.COM ")
    assert users_with_email(root_conn, "isha@example.com") == 1


@pytest.mark.parametrize("field, value, message", [
    ("email", "priya@example.com", "An account with this email already exists."),
    ("phone", "9800000006", "This phone number is already registered."),   # Priya's
])
def test_taken_email_or_phone_shows_a_field_error(client, root_conn, field, value, message):
    users_before = scalar(root_conn, "SELECT COUNT(*) FROM users")
    response = register(client, **{field: value})
    assert response.status_code == 409
    assert message in response.text
    assert scalar(root_conn, "SELECT COUNT(*) FROM users") == users_before


@pytest.mark.parametrize("changes, message", [
    ({"full_name": "  "}, "Enter your name"),
    ({"email": "not-an-email"}, "Enter a valid email address."),
    ({"phone": "98111"}, "Enter a 10-digit phone number."),
    ({"phone": "98111-22233"}, "Enter a 10-digit phone number."),
    ({"password": "short", "password2": "short"}, "Use at least 8 characters."),
    ({"password2": "different-pass"}, "The two passwords don&#39;t match."),
])
def test_invalid_form_shows_a_field_error_and_saves_nothing(client, root_conn, changes, message):
    response = register(client, **changes)
    assert response.status_code == 400
    assert message in response.text
    assert users_with_email(root_conn, "isha@example.com") == 0


def test_form_keeps_what_was_typed_except_the_passwords(client):
    response = register(client, phone="123")
    assert 'value="Isha Verma"' in response.text
    assert "secret-pass" not in response.text


def test_account_number_collision_is_retried(client, root_conn, monkeypatch):
    numbers = iter(["5830461279", "2223334445"])          # Priya's number, then a free one
    monkeypatch.setattr(auth, "new_account_no", lambda: next(numbers))
    assert register(client).status_code == 303
    assert scalar(root_conn, "SELECT a.account_no FROM accounts a JOIN users u USING (user_id) "
                             "WHERE u.email = 'isha@example.com'") == "2223334445"


def test_giving_up_on_account_numbers_leaves_no_user_behind(client, root_conn, monkeypatch):
    monkeypatch.setattr(auth, "new_account_no", lambda: "5830461279")   # always taken
    response = register(client)
    assert response.status_code == 503
    assert "couldn&#39;t open your wallet" in response.text
    # The user row was inserted, then rolled back with the transaction
    assert users_with_email(root_conn, "isha@example.com") == 0


def test_logged_in_user_is_sent_home_from_register(client):
    register(client)
    response = client.get("/register")
    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"
