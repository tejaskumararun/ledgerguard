"""Step 3: the dashboard shows the balance, limits and recent activity."""
import re

from app.formatting import when
from tests.web.helpers import login, scalar


def dashboard_for(client, email):
    login(client, email)
    page = client.get("/dashboard")
    assert page.status_code == 200
    return page.text


def entry_rows(html):
    return re.findall(r'<tr class="entry">(.*?)</tr>', html, re.S)


def test_priya_sees_her_balance_and_wallet_number(client):
    html = dashboard_for(client, "priya@example.com")
    assert "₹5,645.00" in html                  # worked out from db/seed.sql
    assert "5830461279" in html


def test_priya_sees_the_default_limits(client):
    html = dashboard_for(client, "priya@example.com")
    assert "₹25,000.00" in html and "₹50,000.00" in html
    assert html.count("default") == 2


def test_recent_activity_shows_the_newest_ten_entries(client):
    rows = entry_rows(dashboard_for(client, "priya@example.com"))
    assert len(rows) == 10                       # she has 12; the two oldest are left out
    assert "Laptop" in rows[0] and "-₹9,000.00" in rows[0]
    assert not any("Opening deposit" in row for row in rows)


def test_a_withdrawal_shows_the_fee_inside_the_debit(client):
    rows = entry_rows(dashboard_for(client, "priya@example.com"))
    atm = next(row for row in rows if "ATM cash" in row)
    assert "To your bank" in atm and "fee ₹5.00" in atm
    assert 'class="num debit">-₹1,005.00' in atm


def test_credits_and_debits_are_marked(client):
    rows = entry_rows(dashboard_for(client, "priya@example.com"))
    from_rohan = next(row for row in rows if "From Rohan Mehta" in row)
    assert 'class="num credit">₹' in from_rohan


def test_rohans_own_limit_is_shown(client):
    html = dashboard_for(client, "rohan@example.com")
    assert "₹2,000.00" in html
    assert "set by you" in html


def test_a_pending_raise_says_when_it_applies(client, root_conn):
    pending_from = scalar(root_conn, "SELECT pending_from FROM v_effective_limits "
                                     "WHERE account_id = 6 AND limit_type = 'DAILY'")
    html = dashboard_for(client, "ananya@example.com")
    assert "₹34,900.00" in html
    assert f"Raising to ₹1,00,000.00 from {when(pending_from)}" in html
    assert "₹50,000.00" in html                  # still the limit in force


def test_a_frozen_wallet_shows_the_banner(client, root_conn):
    assert "frozen" not in dashboard_for(client, "kabir@example.com")
    root_conn.cursor().execute("CALL sp_freeze_wallet(7, 9)")       # Kabir freezes his own wallet
    assert "Your wallet is frozen." in client.get("/dashboard").text


def test_a_new_wallet_has_no_activity(client, root_conn):
    root_conn.cursor().execute(
        "INSERT INTO users (full_name, email, phone, password_hash) "
        "SELECT 'Isha Verma', 'isha@example.com', '9811122233', password_hash "
        "FROM users WHERE email = 'priya@example.com'")             # same password, demo1234
    root_conn.cursor().execute(
        "INSERT INTO accounts (account_no, user_id) "
        "SELECT '2223334445', user_id FROM users WHERE email = 'isha@example.com'")
    html = dashboard_for(client, "isha@example.com")
    assert "₹0.00" in html
    assert "No activity yet." in html
    assert entry_rows(html) == []
