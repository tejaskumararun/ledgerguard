"""Milestone 3, step 1: role guards on the staff routers, the staff nav and
the pending-approvals count."""
import pytest

from tests.web.helpers import csrf_from, login, scalar

STAFF_PAGES = ["/analyst/alerts", "/analyst/alerts/1", "/approvals", "/admin/users"]


@pytest.mark.parametrize("path", STAFF_PAGES)
def test_a_customer_gets_403_on_staff_pages(client, path):
    login(client, "priya@example.com")
    assert client.get(path).status_code == 403


def test_a_customer_cannot_review_an_alert_even_with_a_valid_form(client, root_conn):
    login(client, "priya@example.com")
    token = csrf_from(client.get("/dashboard"))
    response = client.post("/analyst/alerts/1/review",
                           data={"decision": "FALSE_ALARM", "csrf_token": token})
    assert response.status_code == 403
    assert scalar(root_conn, "SELECT status FROM fraud_alerts WHERE alert_id = 1") == "OPEN"


def test_an_analyst_gets_403_on_admin_pages(client):
    login(client, "analyst@example.com")
    assert client.get("/admin/users").status_code == 403


@pytest.mark.parametrize("path", STAFF_PAGES)
def test_an_admin_can_open_every_staff_page(client, path):
    login(client, "admin@example.com")
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("path", STAFF_PAGES)
def test_an_anonymous_visitor_is_sent_to_login(client, path):
    response = client.get(path)
    assert response.status_code == 303 and response.headers["location"] == "/login"


def test_staff_see_the_pending_approvals_count(client):
    login(client, "analyst@example.com")            # the seed leaves 2 requests waiting
    page = client.get("/analyst/alerts").text
    assert 'Approvals <span class="count">2</span>' in page
    assert 'href="/admin/users"' not in page        # admin links only for admins


def test_admins_see_the_admin_links(client):
    login(client, "admin@example.com")
    page = client.get("/approvals").text
    assert 'href="/admin/users"' in page and 'href="/admin/audit"' in page


def test_customers_see_no_staff_nav(client):
    login(client, "priya@example.com")
    page = client.get("/dashboard").text
    assert 'class="staffnav"' not in page and 'class="count"' not in page


def test_the_open_page_is_marked_in_the_nav(client):
    login(client, "priya@example.com")
    page = client.get("/statement").text
    assert 'class="custnav"' in page
    assert '<a href="/statement" aria-current="page">Statement</a>' in page
    assert '<a href="/dashboard">Wallet</a>' in page               # only one tab is marked


def test_a_staff_tab_stays_marked_on_the_pages_under_it(client):
    login(client, "analyst@example.com")
    page = client.get("/analyst/alerts/1").text
    assert '<a href="/analyst/alerts" aria-current="page">Alerts</a>' in page
    assert 'class="custnav"' not in page
