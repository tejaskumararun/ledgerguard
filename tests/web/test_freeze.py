"""Step 9: a customer freezes their own wallet ("I lost my phone")."""
import pytest

from tests.web.helpers import csrf_from, login, request_key_from, scalar

ROHAN_NO = "6194827305"


@pytest.fixture
def priya(client):
    login(client, "priya@example.com")
    return client


def freeze(client):
    return client.post("/freeze", data={"csrf_token": csrf_from(client.get("/freeze"))})


def test_the_confirmation_page_warns_before_freezing(priya, root_conn):
    page = priya.get("/freeze").text
    # literal template text: only {{ variables }} are escaped, so the ' stays as it is
    assert "can't undo this yourself" in page and "Freeze my wallet</button>" in page
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = 4") == "ACTIVE"


def test_freezing_stops_payments(priya, root_conn):
    response = freeze(priya)
    assert response.status_code == 303
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = 4") == "FROZEN"
    assert "Your wallet is frozen." in priya.get("/dashboard").text

    page = priya.get("/send")
    refused = priya.post("/send", data={"account_no": ROHAN_NO, "amount": "100",
                                        "request_key": request_key_from(page),
                                        "csrf_token": csrf_from(page)})
    assert refused.status_code == 403


def test_the_freeze_is_audited_with_the_customer_as_actor(priya, root_conn):
    freeze(priya)
    assert scalar(root_conn, "SELECT actor_user_id FROM audit_log "
                             "WHERE table_name = 'accounts' AND record_id = 4 "
                             "AND column_name = 'status' AND new_value = 'FROZEN'") == 6


def test_a_frozen_wallet_has_no_freeze_button(priya):
    freeze(priya)
    page = priya.get("/freeze").text
    assert "already frozen" in page and 'action="/freeze"' not in page
    assert 'href="/freeze"' not in priya.get("/dashboard").text


def test_freezing_needs_the_csrf_token(priya, root_conn):
    priya.get("/freeze")
    assert priya.post("/freeze", data={}).status_code == 403
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = 4") == "ACTIVE"
