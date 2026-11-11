"""Step 4: the receipt page, its 404 rule and reversal links."""
from tests.web.helpers import login, scalar


def transfer_id(conn, key):
    return scalar(conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = %s", (key,))


def test_a_withdrawal_receipt_shows_the_fee(client, root_conn):
    login(client, "priya@example.com")
    page = client.get(f"/transfers/{transfer_id(root_conn, 'seed-w01')}")
    assert page.status_code == 200
    assert "Withdrawal to bank" in page.text
    assert "-₹1,001.00" in page.text                       # what left her wallet
    assert "₹1.00" in page.text and "ATM cash" in page.text


def test_the_receiver_sees_a_payment_as_money_in(client, root_conn):
    login(client, "kabir@example.com")
    page = client.get(f"/transfers/{transfer_id(root_conn, 'seed-spike-1')}")  # Priya to Kabir
    assert page.status_code == 200
    assert 'class="amount-line credit">' in page.text
    assert "₹9,000.00" in page.text and "Priya Nair" in page.text


def test_someone_elses_receipt_is_not_found(client, root_conn):
    login(client, "rohan@example.com")                    # not a party to Priya's laptop payment
    page = client.get(f"/transfers/{transfer_id(root_conn, 'seed-spike-1')}")
    assert page.status_code == 404
    assert "Laptop" not in page.text


def test_a_missing_or_malformed_receipt_is_not_found(client):
    login(client, "priya@example.com")
    assert client.get("/transfers/999999").status_code == 404
    assert client.get("/transfers/abc").status_code == 404


def test_a_reversal_and_its_payment_link_to_each_other(client, root_conn):
    # Sneha (user 4) approves Vikram's waiting reversal of Rohan's duplicate dinner payment
    root_conn.cursor().execute("CALL sp_decide_change(1, 4, 'APPROVE', 'Duplicate', @result_id)")
    original = transfer_id(root_conn, "seed-vel-4")
    reversal = transfer_id(root_conn, f"reversal-{original}")

    login(client, "rohan@example.com")
    page = client.get(f"/transfers/{original}")
    assert f'href="/transfers/{reversal}"' in page.text
    page = client.get(f"/transfers/{reversal}")
    assert "Reversal" in page.text
    assert f'href="/transfers/{original}"' in page.text
    assert 'class="amount-line credit">' in page.text      # Rohan gets his ₹300 back
