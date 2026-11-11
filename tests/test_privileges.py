"""The web app's own database login (db/app_user.sql) can use the procedures
but cannot write money, history, alerts, limits, rules, policies, roles or
approvals directly.

Run:  pytest tests/test_privileges.py -v   (MySQL only: the script uses roles)
"""
from decimal import Decimal

import mysql.connector
import pytest

from conftest import ROOT, Bank, connect, run_sql_file

# A test-only copy of the app login, so the tests never touch the real one.
APP_USER = dict(user="lg_app_test", password="test-only-password")
RENAME = {"'ledgerguard_app'": "'lg_app_test'",
          "ledgerguard_app_role": "lg_app_role_test",
          "change-this-password": "test-only-password"}


@pytest.fixture
def app_bank(bank):
    run_sql_file(ROOT / "db" / "app_user.sql", replacements=RENAME)
    conn = connect(**APP_USER)
    yield Bank(conn)
    conn.close()


def test_app_login_can_move_money_through_the_procedure(bank, app_bank):
    ua, a = bank.customer("Aarav")
    _, b = bank.customer("Priya")
    app_bank.add_payee(ua, b, "Priya")                  # the database stamps added_at
    app_bank.deposit(a, 1000)
    app_bank.transfer(a, b, 250)
    app_bank.withdraw(a, 100)
    assert app_bank.balance(a) == Decimal("649.90")   # 1000 - 250 - 100 - Rs 0.10 fee
    assert set(app_bank.verify().values()) == {"PASS"}


@pytest.mark.parametrize("sql, expected_errno", [
    ("UPDATE accounts SET balance = 1000000", 1142),                     # table denied
    ("UPDATE accounts SET status = 'ACTIVE'", 1142),
    ("INSERT INTO accounts (account_no, user_id, balance) VALUES ('5555555555', NULL, 1)", 1143),
    ("INSERT INTO transfers (idempotency_key, from_account_id, to_account_id, amount) "
     "VALUES ('forged-transfer', 1, 3, 100)", 1142),
    ("INSERT INTO ledger_entries VALUES (1, 1, 3, 100)", 1142),
    ("UPDATE fraud_alerts SET status = 'FALSE_ALARM'", 1142),
    ("UPDATE fraud_rules SET is_active = FALSE", 1142),
    ("UPDATE policies SET policy_value = 0", 1142),
    ("UPDATE wallet_limits SET current_amount = 999999", 1142),
    ("INSERT INTO payees (user_id, payee_account_id, nickname, added_at) "      # backdating a payee
     "VALUES (1, 1, 'x', '2020-01-01')", 1143),                                 # would dodge the cap
    ("UPDATE users SET role = 'ADMIN'", 1143),                           # column denied
    ("INSERT INTO users (full_name, email, phone, password_hash, role) "
     "VALUES ('X', 'x@example.com', '9111111111', 'h', 'ADMIN')", 1143),
    ("INSERT INTO approval_requests (change_type, target_id, reason, requested_by) "
     "VALUES ('UNFREEZE_WALLET', 3, 'r', 1)", 1142),
    ("DELETE FROM audit_log", 1142),
    ("CALL sp_evaluate_fraud_rules(1)", 1370),                           # execute denied
])
def test_app_login_cannot_write_directly(bank, app_bank, sql, expected_errno):
    with pytest.raises(mysql.connector.Error) as e:
        app_bank.execute(sql)
    assert e.value.errno == expected_errno


def test_app_login_freezes_and_unfreezes_through_the_procedures(bank, app_bank):
    analyst1 = bank.add_user("Vikram", role="ANALYST")
    analyst2 = bank.add_user("Sneha", role="ANALYST")
    _, a = bank.customer("Aarav")
    app_bank.freeze(a, analyst1)
    req = app_bank.request(analyst1, "UNFREEZE_WALLET", a, reason="Verified")
    app_bank.decide(req, analyst2)
    log = bank.rows("SELECT new_value, actor_user_id FROM audit_log WHERE table_name = 'accounts' "
                    "ORDER BY audit_id")
    assert [(r["new_value"], r["actor_user_id"]) for r in log] == \
        [("FROZEN", analyst1), ("ACTIVE", analyst2)]


def test_app_login_sets_limits_through_the_procedure(bank, app_bank):
    ua, a = bank.customer("Aarav")
    app_bank.set_limit(a, ua, "DAILY", 5000)
    assert app_bank.limit(a, "DAILY")["effective_amount"] == 5000
