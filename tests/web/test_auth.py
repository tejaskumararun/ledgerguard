"""Step 1: login, logout, role redirects, guards and CSRF."""
import pytest

from tests.web.helpers import csrf_from, login


@pytest.mark.parametrize("email, home", [
    ("priya@example.com", "/dashboard"),
    ("analyst@example.com", "/analyst/alerts"),
    ("admin@example.com", "/approvals"),
])
def test_each_role_lands_on_its_home(client, email, home):
    response = login(client, email)
    assert response.status_code == 303
    assert response.headers["location"] == home


def test_customer_sees_the_dashboard(client):
    login(client, "priya@example.com")
    page = client.get("/dashboard")
    assert page.status_code == 200
    assert "Priya Nair" in page.text


def test_email_is_matched_without_case_or_spaces(client):
    assert login(client, "  Priya@Example.COM ").status_code == 303


def test_wrong_password_is_refused(client):
    response = login(client, "priya@example.com", "wrong-password")
    assert response.status_code == 400
    assert "Wrong email or password." in response.text
    assert client.get("/dashboard").headers["location"] == "/login"


def test_unknown_email_gets_the_same_message(client):
    response = login(client, "nobody@example.com")
    assert response.status_code == 400
    assert "Wrong email or password." in response.text


def test_disabled_user_cannot_log_in(client, root_conn):
    root_conn.cursor().execute(
        "UPDATE users SET is_active = FALSE WHERE email = 'kabir@example.com'")
    response = login(client, "kabir@example.com")
    assert response.status_code == 403
    assert "disabled" in response.text


def test_disabling_a_user_ends_their_session(client, root_conn):
    login(client, "priya@example.com")
    assert client.get("/dashboard").status_code == 200
    root_conn.cursor().execute(
        "UPDATE users SET is_active = FALSE WHERE email = 'priya@example.com'")
    response = client.get("/dashboard")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_anonymous_visitor_is_sent_to_login(client):
    response = client.get("/dashboard")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_staff_cannot_open_the_customer_dashboard(client):
    login(client, "analyst@example.com")
    assert client.get("/dashboard").status_code == 403


def test_post_without_csrf_token_is_refused(client):
    client.get("/login")                          # the session now has a token
    response = client.post("/login", data={"email": "priya@example.com",
                                           "password": "demo1234"})
    assert response.status_code == 403


def test_post_with_a_wrong_csrf_token_is_refused(client):
    client.get("/login")
    response = client.post("/login", data={"email": "priya@example.com",
                                           "password": "demo1234", "csrf_token": "forged"})
    assert response.status_code == 403


def test_logout_ends_the_session(client):
    login(client, "priya@example.com")
    token = csrf_from(client.get("/dashboard"))
    response = client.post("/logout", data={"csrf_token": token})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/dashboard").headers["location"] == "/login"


def test_unknown_page_uses_the_error_layout(client):
    page = client.get("/no-such-page")
    assert page.status_code == 404
    assert "Page not found" in page.text
