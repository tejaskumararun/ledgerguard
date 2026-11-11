"""Milestone 3, step 4: the staff wallet and transfer pages, staff freezing,
and filing unfreeze and reversal requests (the maker step)."""
import pytest

from tests.web.helpers import csrf_from, login, scalar

AARAV, KABIR = 3, 7


def transfer_id(conn, key):
    return scalar(conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = %s", (key,))


def status_of(conn, account_id):
    return scalar(conn, "SELECT status FROM accounts WHERE account_id = %s", (account_id,))


def pending_count(conn, change_type, target_id):
    return scalar(conn, "SELECT COUNT(*) FROM approval_requests WHERE change_type = %s "
                        "AND target_id = %s AND status = 'PENDING'", (change_type, target_id))


def staff_freeze(client, account_id, back=""):
    token = csrf_from(client.get(f"/analyst/accounts/{account_id}"))
    return client.post(f"/analyst/accounts/{account_id}/freeze",
                       data={"csrf_token": token, "back": back})


def file_request(client, change_type, target_id, reason="Customer called support", back="", **extra):
    token = csrf_from(client.get("/analyst/alerts"))
    return client.post("/requests", data={"change_type": change_type, "target_id": target_id,
                                          "reason": reason, "back": back, "csrf_token": token,
                                          **extra})


@pytest.fixture
def vikram(client):
    login(client, "analyst@example.com")
    return client


# -- the wallet page ---------------------------------------------------------------

def test_the_wallet_page_shows_owner_balance_alerts_and_entries(vikram):
    page = vikram.get(f"/analyst/accounts/{AARAV}").text
    assert "Wallet 4721093856" in page and "Aarav Sharma" in page
    assert "₹19,900.00" in page                         # his withdrawal is on hold, not taken
    assert "On hold for review:" in page and "₹18,518.50" in page
    assert "Balance drain" in page and "Freeze wallet now" in page
    assert page.count('<tr class="entry">') == 7


@pytest.mark.parametrize("account_id", [1, 2, 999999])  # SYSTEM, FEES, missing
def test_only_wallets_have_a_wallet_page(vikram, account_id):
    assert vikram.get(f"/analyst/accounts/{account_id}").status_code == 404


# -- staff freeze ------------------------------------------------------------------

def test_staff_can_freeze_a_wallet_at_once(vikram, root_conn):
    response = staff_freeze(vikram, KABIR)
    assert response.status_code == 303
    assert response.headers["location"] == f"/analyst/accounts/{KABIR}"
    assert status_of(root_conn, KABIR) == "FROZEN"
    assert scalar(root_conn, "SELECT actor_user_id FROM audit_log WHERE table_name = 'accounts' "
                             "AND record_id = %s AND new_value = 'FROZEN'", (KABIR,)) == 3
    page = vikram.get(f"/analyst/accounts/{KABIR}").text
    assert "This wallet is frozen." in page and "Request unfreeze" in page


def test_freezing_returns_to_the_alert_page(vikram):
    assert staff_freeze(vikram, AARAV, back="/analyst/alerts/4").headers["location"] == "/analyst/alerts/4"


@pytest.mark.parametrize("back", ["https://evil.example/login", "//evil.example", "/dashboard",
                                  "/analyst/accounts/7?x=1"])
def test_back_cannot_send_staff_to_another_site(vikram, back):
    assert staff_freeze(vikram, KABIR, back=back).headers["location"] == f"/analyst/accounts/{KABIR}"


# -- unfreeze requests -----------------------------------------------------------

def test_requesting_an_unfreeze(vikram, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 9)", (KABIR,))      # Kabir froze it
    response = file_request(vikram, "UNFREEZE_WALLET", KABIR)
    assert response.headers["location"] == "/approvals"
    assert "filed. A different analyst or admin must approve it." in vikram.get("/approvals").text
    assert status_of(root_conn, KABIR) == "FROZEN"                          # nothing applied yet
    page = vikram.get(f"/analyst/accounts/{KABIR}").text
    assert "Unfreeze requested by Vikram Rao" in page and "Request unfreeze" not in page


def test_the_maker_comes_from_the_session(vikram, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 9)", (KABIR,))
    file_request(vikram, "UNFREEZE_WALLET", KABIR, requested_by="4", actor_id="4")   # forged
    assert scalar(root_conn, "SELECT requested_by FROM approval_requests "
                             "WHERE change_type = 'UNFREEZE_WALLET'") == 3


def test_an_unfreeze_needs_a_reason(vikram, root_conn):
    root_conn.cursor().execute("CALL sp_freeze_wallet(%s, 9)", (KABIR,))
    response = file_request(vikram, "UNFREEZE_WALLET", KABIR, reason="   ",
                            back=f"/analyst/accounts/{KABIR}")
    assert response.headers["location"] == f"/analyst/accounts/{KABIR}"
    assert "Give a reason for the change" in vikram.get(f"/analyst/accounts/{KABIR}").text
    assert pending_count(root_conn, "UNFREEZE_WALLET", KABIR) == 0


def test_an_active_wallet_cannot_be_unfrozen(vikram, root_conn):
    file_request(vikram, "UNFREEZE_WALLET", KABIR)
    assert "That wallet is not frozen" in vikram.get(f"/analyst/accounts/{KABIR}").text
    assert pending_count(root_conn, "UNFREEZE_WALLET", KABIR) == 0


# -- reversal requests -------------------------------------------------------------

def test_requesting_a_reversal_from_the_transfer_page(vikram, root_conn):
    payment = transfer_id(root_conn, "seed-vel-5")              # Rohan paid Priya ₹100
    page = vikram.get(f"/analyst/transfers/{payment}").text
    assert "Request reversal" in page
    file_request(vikram, "REVERSE_TRANSFER", payment, back=f"/analyst/transfers/{payment}")
    assert pending_count(root_conn, "REVERSE_TRANSFER", payment) == 1
    assert "A reversal was requested by Vikram Rao" in vikram.get(f"/analyst/transfers/{payment}").text


def test_a_payment_cannot_be_requested_for_reversal_twice(vikram, root_conn):
    duplicate = transfer_id(root_conn, "seed-vel-4")            # the seed already asked for this one
    assert "Request reversal" not in vikram.get(f"/analyst/transfers/{duplicate}").text
    file_request(vikram, "REVERSE_TRANSFER", duplicate, back=f"/analyst/transfers/{duplicate}")
    assert ("A reversal of this payment is already waiting for approval"
            in vikram.get(f"/analyst/transfers/{duplicate}").text)
    assert pending_count(root_conn, "REVERSE_TRANSFER", duplicate) == 1


def test_a_withdrawal_cannot_be_reversed(vikram, root_conn):
    withdrawal = transfer_id(root_conn, "seed-drain-1")
    assert "Request reversal" not in vikram.get("/analyst/alerts/4").text
    file_request(vikram, "REVERSE_TRANSFER", withdrawal, back="/analyst/alerts/4")   # forged
    assert "Only a wallet-to-wallet payment can be reversed" in vikram.get("/analyst/alerts/4").text
    assert pending_count(root_conn, "REVERSE_TRANSFER", withdrawal) == 0


def test_other_change_types_have_their_own_pages(vikram, root_conn):
    file_request(vikram, "UPDATE_POLICY", 1, back=f"/analyst/accounts/{KABIR}")
    assert "Choose an unfreeze or a reversal." in vikram.get(f"/analyst/accounts/{KABIR}").text
    assert scalar(root_conn, "SELECT COUNT(*) FROM approval_requests") == 2      # the seed's two


def test_customers_cannot_file_requests(client, root_conn):
    login(client, "priya@example.com")
    token = csrf_from(client.get("/dashboard"))
    response = client.post("/requests", data={"change_type": "UNFREEZE_WALLET", "target_id": 4,
                                              "reason": "please", "csrf_token": token})
    assert response.status_code == 403
