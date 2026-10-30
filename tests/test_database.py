"""Tests for db/schema.sql: money movement, idempotency, fraud rules,
append-only guards, audit logging, statements and the ledger health check.
Limits, fees, reversals and approvals are in test_features.py.

Run:  pytest tests/test_database.py -v
"""
from datetime import datetime, timedelta
from decimal import Decimal

import mysql.connector
import pytest

D = Decimal
CHECK_FAILED = {3819, 4025}   # MySQL, MariaDB (XAMPP)


def errno_of(excinfo):
    return excinfo.value.errno


# --------------------------------------------------------------------------- #
# Schema shape
# --------------------------------------------------------------------------- #
def test_schema_has_expected_objects(bank):
    count = lambda sql: bank.scalar(sql, (bank.conn.database,))
    assert count("SELECT COUNT(*) FROM information_schema.tables "
                 "WHERE table_schema = %s AND table_type = 'BASE TABLE'") == 11
    assert count("SELECT COUNT(*) FROM information_schema.views WHERE table_schema = %s") == 2
    assert count("SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema = %s") == 16
    assert count("SELECT COUNT(*) FROM information_schema.routines "
                 "WHERE routine_schema = %s AND routine_type = 'PROCEDURE'") == 9
    assert bank.scalar("SELECT COUNT(*) FROM fraud_rules") == 5
    assert bank.scalar("SELECT COUNT(*) FROM policies") == 8
    assert bank.system_account is not None and bank.fees_account is not None


# --------------------------------------------------------------------------- #
# Moving money
# --------------------------------------------------------------------------- #
def test_deposit_payment_withdrawal_keep_books_balanced(bank):
    _, a = bank.customer("Aarav", deposit=5000)
    _, b = bank.customer("Priya")
    bank.transfer(a, b, 1200)
    bank.withdraw(b, 200)                                         # plus the Rs 5 minimum fee

    assert bank.balance(a) == D("3800.00")
    assert bank.balance(b) == D("995.00")
    assert bank.balance(bank.system_account) == D("-4800.00")   # money that came in from outside
    assert bank.balance(bank.fees_account) == D("5.00")
    assert bank.scalar("SELECT SUM(amount) FROM ledger_entries") == 0
    assert bank.scalar("SELECT COUNT(*) FROM ledger_entries") == 7  # 2 + 2 + 3 lines
    assert set(bank.verify().values()) == {"PASS"}

    types = [r["transfer_type"] for r in bank.rows(
        "SELECT transfer_type FROM v_transfer_details ORDER BY transfer_id")]
    assert types == ["DEPOSIT", "PAYMENT", "WITHDRAWAL"]


def test_insufficient_funds_changes_nothing(bank):
    _, a = bank.customer("Aarav", deposit=100)
    _, b = bank.customer("Priya")
    before = bank.scalar("SELECT COUNT(*) FROM transfers")
    with pytest.raises(mysql.connector.Error) as e:
        bank.transfer(a, b, 500)
    assert errno_of(e) == 5006
    assert bank.scalar("SELECT COUNT(*) FROM transfers") == before
    assert bank.balance(a) == D("100.00")
    assert bank.balance(b) == D("0.00")


def test_validation_errors(bank):
    _, a = bank.customer("Aarav", deposit=100)
    _, b = bank.customer("Priya")
    cases = [
        (dict(from_id=a, to_id=b, amount=0), 5001),
        (dict(from_id=a, to_id=b, amount=-5), 5001),
        (dict(from_id=a, to_id=a, amount=10), 5002),
        (dict(from_id=a, to_id=999999, amount=10), 5003),
        (dict(from_id=a, to_id=b, amount=10, key="short"), 5000),
        (dict(from_id=a, to_id=bank.fees_account, amount=10), 5008),
    ]
    for kwargs, expected in cases:
        with pytest.raises(mysql.connector.Error) as e:
            bank.transfer(**kwargs)
        assert errno_of(e) == expected, kwargs


def test_retry_with_same_key_pays_once(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    first = bank.transfer(a, b, 300, key="request-0001")
    retry = bank.transfer(a, b, 300, key="request-0001")
    assert first[1] == "CREATED"
    assert retry == (first[0], "REPLAYED")
    assert bank.balance(a) == D("700.00")
    assert bank.scalar("SELECT COUNT(*) FROM transfers WHERE idempotency_key = 'request-0001'") == 1


def test_retry_is_answered_even_after_balance_is_spent(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    first = bank.transfer(a, b, 1000, key="request-0002")
    assert bank.transfer(a, b, 1000, key="request-0002") == (first[0], "REPLAYED")


def test_key_reused_for_different_transfer_is_refused(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    bank.transfer(a, b, 300, key="request-0003")
    with pytest.raises(mysql.connector.Error) as e:
        bank.transfer(a, b, 400, key="request-0003")
    assert errno_of(e) == 5007


def test_frozen_wallets_cannot_send_or_receive(bank):
    admin = bank.add_user("Admin", role="ADMIN")
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya", deposit=1000)
    bank.act_as(admin)
    bank.execute("UPDATE accounts SET status = 'FROZEN' WHERE account_id = %s", (a,))
    with pytest.raises(mysql.connector.Error) as e:
        bank.transfer(a, b, 10)
    assert errno_of(e) == 5004
    with pytest.raises(mysql.connector.Error) as e:
        bank.transfer(b, a, 10)
    assert errno_of(e) == 5005

    log = bank.rows("SELECT * FROM audit_log WHERE table_name = 'accounts'")
    assert len(log) == 1
    assert (log[0]["column_name"], log[0]["old_value"], log[0]["new_value"],
            log[0]["actor_user_id"]) == ("status", "ACTIVE", "FROZEN", admin)


def test_balance_updates_are_not_audited(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    assert bank.scalar("SELECT COUNT(*) FROM audit_log") == 0


# --------------------------------------------------------------------------- #
# Integrity guards
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("sql", [
    "UPDATE transfers SET amount = 1",
    "DELETE FROM transfers",
    "UPDATE ledger_entries SET amount = amount",
    "DELETE FROM ledger_entries",
])
def test_history_is_append_only(bank, sql):
    _, a = bank.customer("Aarav", deposit=1000)
    with pytest.raises(mysql.connector.Error) as e:
        bank.execute(sql)
    assert errno_of(e) == 5010


def test_audit_log_is_append_only(bank):
    admin = bank.add_user("Admin", role="ADMIN")
    _, a = bank.customer("Aarav")
    bank.act_as(admin)
    bank.execute("UPDATE accounts SET status = 'FROZEN' WHERE account_id = %s", (a,))
    for sql in ("UPDATE audit_log SET new_value = 'ACTIVE'", "DELETE FROM audit_log"):
        with pytest.raises(mysql.connector.Error) as e:
            bank.execute(sql)
        assert errno_of(e) == 5010


def test_wallet_balance_cannot_go_negative_even_by_hand(bank):
    _, a = bank.customer("Aarav", deposit=100)
    with pytest.raises(mysql.connector.Error) as e:
        bank.execute("UPDATE accounts SET balance = -1 WHERE account_id = %s", (a,))
    assert errno_of(e) in CHECK_FAILED


def test_ledger_check_catches_a_tampered_balance(bank):
    _, a = bank.customer("Aarav", deposit=100)
    bank.execute("UPDATE accounts SET balance = balance + 50 WHERE account_id = %s", (a,))
    checks = bank.verify()
    assert checks["Accounts whose cached balance differs from the ledger"] == "FAIL"
    assert checks["All ledger entries sum to zero"] == "PASS"


# --------------------------------------------------------------------------- #
# Fraud rules
# --------------------------------------------------------------------------- #
def test_deposits_never_raise_alerts(bank):
    _, a = bank.customer("Aarav")
    for _ in range(6):
        bank.deposit(a, 90000)
    assert bank.alerts() == []


def test_velocity_fires_once_on_fifth_quick_transfer(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    ids = [bank.transfer(a, b, 10)[0] for _ in range(6)]
    alerts = bank.alerts("VELOCITY")
    assert len(alerts) == 1                      # the 6th does not raise a second one
    assert alerts[0]["transfer_id"] == ids[4]
    assert alerts[0]["severity"] == "MEDIUM"
    assert alerts[0]["details"] == "5 outgoing transfers within 10 minutes"


def test_velocity_ignores_transfers_spread_out(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    start = datetime.now() - timedelta(hours=2)
    for i in range(5):
        bank.set_clock(start + timedelta(minutes=15 * i))
        bank.transfer(a, b, 10)
    bank.reset_clock()
    assert bank.alerts("VELOCITY") == []


def test_amount_spike(bank):
    _, a = bank.customer("Aarav", deposit=20000)
    _, b = bank.customer("Priya")
    start = datetime.now() - timedelta(days=5)
    for i in range(3):
        bank.set_clock(start + timedelta(days=i))
        bank.transfer(a, b, 400)
    bank.reset_clock()
    bank.transfer(a, b, 1900)                    # below the Rs 2,000 floor
    assert bank.alerts("AMOUNT_SPIKE") == []
    spike = bank.transfer(a, b, 5000)[0]         # 5000 >= 5 x avg(400, 400, 400, 1900) = 3875
    alerts = bank.alerts("AMOUNT_SPIKE")
    assert [x["transfer_id"] for x in alerts] == [spike]
    assert alerts[0]["details"] == "Amount is 6.5x the average of Rs 775.00 over the last 4 transfers"


def test_amount_spike_needs_three_earlier_transfers(bank):
    ua, a = bank.customer("Aarav", deposit=20000)
    _, b = bank.customer("Priya")
    bank.add_payee(ua, b, "Priya", added_at=datetime.now() - timedelta(days=2))  # no new-payee cap
    bank.transfer(a, b, 100)
    bank.transfer(a, b, 100)
    bank.transfer(a, b, 5000)
    assert bank.alerts("AMOUNT_SPIKE") == []


def test_new_payee_large_amount(bank):
    ua, a = bank.customer("Aarav", deposit=50000)
    _, b = bank.customer("Priya")
    _, c = bank.customer("Kabir")
    bank.add_payee(ua, c, "Kabir", added_at=datetime.now() - timedelta(days=2))  # saved, never paid
    bank.transfer(a, b, 500)                     # small first payment: fine
    first_big = bank.transfer(a, c, 10000)[0]    # first payment to Kabir, Rs 10,000: held
    second_big = bank.transfer(a, c, 10000)[0]   # still new: the first one never went through
    analyst = bank.add_user("Vikram", "ANALYST")
    for alert in bank.alerts("NEW_PAYEE_LARGE"):  # both released
        bank.call("sp_review_alert", (alert["alert_id"], analyst, "FALSE_ALARM", None))
    bank.transfer(a, c, 10000)                   # Kabir is no longer new
    bank.withdraw(a, 10000)                      # the bank is not a payee
    alerts = bank.alerts("NEW_PAYEE_LARGE")
    assert [x["transfer_id"] for x in alerts] == [first_big, second_big]
    assert alerts[0]["severity"] == "HIGH"


def test_balance_drain(bank):
    _, a = bank.customer("Aarav", deposit=10000)
    _, b = bank.customer("Priya", deposit=4400)
    _, c = bank.customer("Kabir")
    drain = bank.withdraw(a, 9000)[0]            # 90% of Rs 10,000
    bank.transfer(b, c, 4000)                    # 91%, but under the Rs 5,000 floor
    alerts = bank.alerts("BALANCE_DRAIN")
    assert [x["transfer_id"] for x in alerts] == [drain]
    assert alerts[0]["details"] == "Takes 90% of the balance of Rs 10,000.00"


def test_inactive_rule_does_not_fire(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    bank.execute("UPDATE fraud_rules SET is_active = FALSE WHERE rule_code = 'VELOCITY'")
    for _ in range(5):
        bank.transfer(a, b, 10)
    assert bank.alerts("VELOCITY") == []


def test_editing_a_threshold_takes_effect_and_is_audited(bank):
    analyst = bank.add_user("Analyst", role="ANALYST")
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    bank.act_as(analyst)
    bank.execute("UPDATE fraud_rules SET count_threshold = 3 WHERE rule_code = 'VELOCITY'")
    for _ in range(3):
        bank.transfer(a, b, 10)
    assert len(bank.alerts("VELOCITY")) == 1
    log = bank.rows("SELECT * FROM audit_log WHERE table_name = 'fraud_rules'")
    assert [(r["column_name"], r["old_value"], r["new_value"], r["actor_user_id"]) for r in log] \
        == [("count_threshold", "5", "3", analyst)]


def test_rule_parameters_are_checked(bank):
    with pytest.raises(mysql.connector.Error) as e:
        bank.execute("UPDATE fraud_rules SET factor = 1.5 WHERE rule_code = 'BALANCE_DRAIN'")
    assert errno_of(e) in CHECK_FAILED


# --------------------------------------------------------------------------- #
# Analyst review
# --------------------------------------------------------------------------- #
def make_drain_alert(bank):
    _, a = bank.customer("Aarav", deposit=10000)
    bank.withdraw(a, 9500)
    return a, bank.alerts("BALANCE_DRAIN")[0]["alert_id"]


def test_confirming_fraud_freezes_the_sender_and_is_audited(bank):
    analyst = bank.add_user("Analyst", role="ANALYST")
    a, alert_id = make_drain_alert(bank)
    bank.call("sp_review_alert", (alert_id, analyst, "CONFIRMED_FRAUD", "Customer did not recognise it"))

    alert = bank.rows("SELECT * FROM fraud_alerts WHERE alert_id = %s", (alert_id,))[0]
    assert alert["status"] == "CONFIRMED_FRAUD"
    assert alert["reviewed_by"] == analyst and alert["reviewed_at"] is not None
    assert bank.scalar("SELECT status FROM accounts WHERE account_id = %s", (a,)) == "FROZEN"

    log = {(r["table_name"], r["column_name"]): r for r in bank.rows("SELECT * FROM audit_log")}
    assert log[("fraud_alerts", "status")]["new_value"] == "CONFIRMED_FRAUD"
    assert log[("accounts", "status")]["new_value"] == "FROZEN"
    assert {r["actor_user_id"] for r in log.values()} == {analyst}


def test_false_alarm_leaves_wallet_active(bank):
    analyst = bank.add_user("Analyst", role="ANALYST")
    a, alert_id = make_drain_alert(bank)
    bank.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", "Rent payment"))
    assert bank.scalar("SELECT status FROM accounts WHERE account_id = %s", (a,)) == "ACTIVE"


def test_review_errors(bank):
    analyst = bank.add_user("Analyst", role="ANALYST")
    customer, _ = bank.customer("Rohan")
    _, alert_id = make_drain_alert(bank)
    cases = [
        ((alert_id, customer, "FALSE_ALARM", None), 5022),   # customers cannot review
        ((alert_id, analyst, "MAYBE", None), 5023),
        ((999999, analyst, "FALSE_ALARM", None), 5020),
    ]
    for args, expected in cases:
        with pytest.raises(mysql.connector.Error) as e:
            bank.call("sp_review_alert", args)
        assert errno_of(e) == expected
    bank.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", None))
    with pytest.raises(mysql.connector.Error) as e:
        bank.call("sp_review_alert", (alert_id, analyst, "CONFIRMED_FRAUD", None))
    assert errno_of(e) == 5021


# --------------------------------------------------------------------------- #
# Statement
# --------------------------------------------------------------------------- #
def test_statement_running_balance(bank):
    _, a = bank.customer("Aarav")
    _, b = bank.customer("Priya", deposit=1000)
    old = datetime.now() - timedelta(days=10)
    bank.set_clock(old)
    bank.deposit(a, 1000)                        # before the statement period
    bank.reset_clock()
    bank.deposit(a, 500)
    bank.transfer(a, b, 300, note="Dinner")
    bank.transfer(b, a, 50)
    today = datetime.now().date()
    rows = bank.call("sp_account_statement", (a, today - timedelta(days=1), today))[0]
    assert [r["transfer_type"] for r in rows] == ["DEPOSIT", "PAYMENT", "PAYMENT"]
    assert [r["amount"] for r in rows] == [D("500.00"), D("-300.00"), D("50.00")]
    assert [r["entry_side"] for r in rows] == ["CREDIT", "DEBIT", "CREDIT"]   # from the sign
    assert [r["running_balance"] for r in rows] == [D("1500.00"), D("1200.00"), D("1250.00")]
    assert rows[1]["counterparty_name"] == "Priya" and rows[1]["note"] == "Dinner"
    assert rows[0]["counterparty_name"] == "External bank"
