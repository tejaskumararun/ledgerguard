"""Step 7: saved payees: list, add, remove, and pay one from the send page."""
import re

import pytest

from tests.web.helpers import csrf_from, login, request_key_from, scalar, text_of

AARAV_NO, PRIYA_NO, ROHAN_NO = "4721093856", "5830461279", "6194827305"


def add(client, account_no, nickname):
    token = csrf_from(client.get("/payees"))
    return client.post("/payees", data={"account_no": account_no, "nickname": nickname,
                                        "csrf_token": token})


def remove(client, payee_account_id):
    token = csrf_from(client.get("/payees"))
    return client.post(f"/payees/{payee_account_id}/delete", data={"csrf_token": token})


def payee_rows(page):
    return re.findall(r'<tr class="payee">(.*?)</tr>', page.text, re.S)


def payee_exists(conn, user_id, account_id):
    return scalar(conn, "SELECT COUNT(*) FROM payees WHERE user_id = %s AND payee_account_id = %s",
                  (user_id, account_id)) == 1


@pytest.fixture
def rohan(client):
    login(client, "rohan@example.com")          # one payee in the seed: Aarav S
    return client


def test_the_list_shows_saved_payees_and_the_cap(client):
    login(client, "priya@example.com")
    page = client.get("/payees")
    assert len(payee_rows(page)) == 4
    assert "Kabir (laptop)" in page.text and "Kabir Singh" in page.text
    assert "at most ₹5,000.00 in their first 24 hours" in text_of(page)


def test_adding_a_payee_says_they_are_capped(rohan, root_conn):
    response = add(rohan, PRIYA_NO, "Priya")
    assert response.status_code == 303
    page = rohan.get("/payees")
    assert "Saved Priya. A new payee can receive at most ₹5,000.00" in page.text
    new_row = next(row for row in payee_rows(page) if "Priya Nair" in row)
    assert ">new<" in new_row
    assert payee_exists(root_conn, 7, 4)


@pytest.mark.parametrize("account_no, nickname, status, message", [
    (AARAV_NO, "Aarav again", 409, "You have already saved this wallet."),
    (PRIYA_NO, "Aarav S", 409, "You already use this nickname for another payee."),
    (ROHAN_NO, "Me", 400, "You can&#39;t save your own wallet as a payee."),
    ("1000000001", "Fees", 404, "No wallet has that account number."),
    ("123", "Short", 400, "Enter the 10-digit wallet number."),
    (PRIYA_NO, "  ", 400, "Give a nickname of at most 50 characters."),
    (PRIYA_NO, "x" * 51, 400, "Give a nickname of at most 50 characters."),
])
def test_a_bad_payee_shows_a_field_error(rohan, account_no, nickname, status, message):
    response = add(rohan, account_no, nickname)
    assert response.status_code == status
    assert message in response.text


def test_removing_a_payee(rohan, root_conn):
    assert remove(rohan, 3).status_code == 303          # Aarav's wallet
    assert not payee_exists(root_conn, 7, 3)
    assert remove(rohan, 3).status_code == 404          # already gone


def test_you_cannot_remove_someone_elses_payee(rohan, root_conn):
    # Priya (user 6) saved Rohan's wallet (5). Rohan forging that URL reaches
    # only his own rows, because the owner comes from the session.
    assert remove(rohan, 5).status_code == 404
    assert payee_exists(root_conn, 6, 5)


def test_paying_a_saved_payee(client):
    login(client, "priya@example.com")
    page = client.get("/send")
    assert "Rohan M (Rohan Mehta)" in page.text
    response = client.post("/send", data={"payee_no": ROHAN_NO, "account_no": "", "amount": "100",
                                          "request_key": request_key_from(page),
                                          "csrf_token": csrf_from(page)})
    assert response.status_code == 303
    assert "Rohan Mehta" in client.get(response.headers["location"]).text


def test_a_payee_and_a_different_number_together_are_refused(client):
    login(client, "priya@example.com")
    page = client.get("/send")
    response = client.post("/send", data={"payee_no": ROHAN_NO, "account_no": AARAV_NO,
                                          "amount": "100", "request_key": request_key_from(page),
                                          "csrf_token": csrf_from(page)})
    assert response.status_code == 400
    assert "Choose a saved payee or type a number, not both." in response.text


def test_the_pay_link_fills_in_the_wallet_number(client):
    login(client, "priya@example.com")
    assert f'value="{ROHAN_NO}"' in client.get(f"/send?to={ROHAN_NO}").text


def test_saving_a_payee_does_not_lift_the_cap(client):
    login(client, "kabir@example.com")          # has never paid Rohan
    add(client, ROHAN_NO, "Rohan")
    page = client.get("/send")
    response = client.post("/send", data={"payee_no": ROHAN_NO, "amount": "6000",
                                          "request_key": request_key_from(page),
                                          "csrf_token": csrf_from(page)})
    assert response.status_code == 409
    assert "New recipient: at most ₹5,000.00" in response.text
