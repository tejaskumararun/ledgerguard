"""Payments held for review: a transfer that raises a HIGH alert commits with
no ledger lines, its money stays reserved in the sender's wallet, and the
analyst's decision on the alert releases it (false alarm) or rejects it
(confirmed fraud). Also the fifth rule, REPEATED_ALERTS.

Run:  pytest tests/test_holds.py -v
"""
from datetime import datetime, timedelta

import mysql.connector
import pytest

from tests.test_database import D, errno_of


def lines(bank, transfer_id):
    return bank.scalar("SELECT COUNT(*) FROM ledger_entries WHERE transfer_id = %s", (transfer_id,))


def status(bank, transfer_id):
    return bank.scalar("SELECT status FROM v_transfer_details WHERE transfer_id = %s", (transfer_id,))


def rules_on(bank, transfer_id):
    return {a["rule_code"] for a in bank.alerts() if a["transfer_id"] == transfer_id}


def review(bank, transfer_id, analyst, decision="FALSE_ALARM"):
    """Decide every open alert on one transfer."""
    for alert in bank.alerts():
        if alert["transfer_id"] == transfer_id and alert["status"] == "OPEN":
            bank.call("sp_review_alert", (alert["alert_id"], analyst, decision, None))


def held_withdrawal(bank):
    """Rs 9,500 of Rs 10,000 to the bank: BALANCE_DRAIN, HIGH, so it is held.
    The fee is Rs 9.50 (0.1%)."""
    _, a = bank.customer("Aarav", deposit=10000)
    transfer_id, result = bank.withdraw(a, 9500)
    return a, transfer_id, result


def held_payment(bank, amount=10000):
    """A first payment of Rs 10,000 to a payee saved two days ago:
    NEW_PAYEE_LARGE, HIGH, so it is held. Its only alert."""
    ua, a = bank.customer("Aarav", deposit=50000)
    _, c = bank.customer("Kabir")
    bank.add_payee(ua, c, "Kabir", added_at=datetime.now() - timedelta(days=2))
    transfer_id, result = bank.transfer(a, c, amount)
    return a, c, transfer_id, result


def unfreeze(bank, account_id):
    maker, checker = bank.add_user("Vikram", "ANALYST"), bank.add_user("Sneha", "ANALYST")
    bank.decide(bank.request(maker, "UNFREEZE_WALLET", account_id), checker)


# --------------------------------------------------------------------------- #
# Holding
# --------------------------------------------------------------------------- #
def test_a_high_alert_holds_the_payment(bank):
    a, withdrawal, result = held_withdrawal(bank)
    assert result == "HELD"
    assert rules_on(bank, withdrawal) == {"BALANCE_DRAIN"}
    assert lines(bank, withdrawal) == 0
    assert status(bank, withdrawal) == "HELD"
    assert bank.balance(a) == D("10000.00")              # no money moved
    assert bank.balance(bank.fees_account) == D("0.00")
    checks = bank.verify()
    assert len(checks) == 5 and set(checks.values()) == {"PASS"}


def test_a_medium_alert_does_not_hold(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    results = [bank.transfer(a, b, 10)[1] for _ in range(5)]   # the 5th raises VELOCITY
    assert results == ["CREATED"] * 5
    assert [x["severity"] for x in bank.alerts()] == ["MEDIUM"]


def test_held_money_is_reserved(bank):
    a, _, _ = held_withdrawal(bank)
    _, b = bank.customer("Priya")
    with pytest.raises(mysql.connector.Error) as e:
        bank.transfer(a, b, 600)                          # only Rs 490.50 is free
    assert errno_of(e) == 5006
    assert e.value.msg == "Insufficient funds (Rs 9,509.50 is on hold)"
    assert bank.transfer(a, b, D("490.50"))[1] == "CREATED"
    assert bank.balance(a) == D("9509.50")
    assert set(bank.verify().values()) == {"PASS"}


def test_replaying_a_held_payment_returns_it(bank):
    _, a = bank.customer("Aarav", deposit=10000)
    first = bank.withdraw(a, 9500, key="held-withdrawal-1")
    again = bank.withdraw(a, 9500, key="held-withdrawal-1")
    assert first[1] == "HELD"
    assert again == (first[0], "REPLAYED")
    assert bank.scalar("SELECT COUNT(*) FROM transfers WHERE from_account_id = %s", (a,)) == 1


# --------------------------------------------------------------------------- #
# Releasing and rejecting
# --------------------------------------------------------------------------- #
def test_a_false_alarm_releases_the_payment(bank):
    analyst = bank.add_user("Vikram", "ANALYST")
    a, withdrawal, _ = held_withdrawal(bank)
    review(bank, withdrawal, analyst, "FALSE_ALARM")
    assert lines(bank, withdrawal) == 3                   # debit, credit and the fee
    assert status(bank, withdrawal) == "COMPLETED"
    assert bank.balance(a) == D("490.50")
    assert bank.balance(bank.fees_account) == D("9.50")
    assert bank.status(a) == "ACTIVE"
    assert set(bank.verify().values()) == {"PASS"}


def test_confirming_fraud_rejects_the_payment(bank):
    analyst = bank.add_user("Vikram", "ANALYST")
    a, withdrawal, _ = held_withdrawal(bank)
    review(bank, withdrawal, analyst, "CONFIRMED_FRAUD")
    assert status(bank, withdrawal) == "REJECTED"
    assert lines(bank, withdrawal) == 0
    assert bank.status(a) == "FROZEN"
    assert bank.balance(a) == D("10000.00")
    assert set(bank.verify().values()) == {"PASS"}

    unfreeze(bank, a)                                     # the reservation is gone too
    _, b = bank.customer("Priya")
    assert bank.transfer(a, b, 4000)[1] == "CREATED"


def test_a_payment_with_several_alerts_waits_for_all_of_them(bank):
    analyst = bank.add_user("Vikram", "ANALYST")
    ua, a = bank.customer("Aarav", deposit=12000)
    _, c = bank.customer("Kabir")
    bank.add_payee(ua, c, "Kabir", added_at=datetime.now() - timedelta(days=2))
    payment, result = bank.transfer(a, c, 11000)          # new payee, and 92% of the balance
    assert result == "HELD"
    assert rules_on(bank, payment) == {"NEW_PAYEE_LARGE", "BALANCE_DRAIN", "REPEATED_ALERTS"}

    alerts = [x["alert_id"] for x in bank.alerts() if x["transfer_id"] == payment]
    for alert_id in alerts[:-1]:
        bank.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", None))
        assert status(bank, payment) == "HELD"
    bank.call("sp_review_alert", (alerts[-1], analyst, "FALSE_ALARM", None))
    assert status(bank, payment) == "COMPLETED"
    assert bank.balance(c) == D("11000.00")


def test_one_confirmed_alert_rejects_even_if_the_others_are_false_alarms(bank):
    analyst = bank.add_user("Vikram", "ANALYST")
    ua, a = bank.customer("Aarav", deposit=12000)
    _, c = bank.customer("Kabir")
    bank.add_payee(ua, c, "Kabir", added_at=datetime.now() - timedelta(days=2))
    payment = bank.transfer(a, c, 11000)[0]
    alerts = [x["alert_id"] for x in bank.alerts() if x["transfer_id"] == payment]
    bank.call("sp_review_alert", (alerts[0], analyst, "CONFIRMED_FRAUD", None))
    for alert_id in alerts[1:]:
        bank.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", None))
    assert status(bank, payment) == "REJECTED"
    assert bank.balance(c) == D("0.00")


@pytest.mark.parametrize("frozen", ["sender", "receiver"])
def test_release_is_refused_while_a_wallet_is_frozen(bank, frozen):
    analyst = bank.add_user("Vikram", "ANALYST")
    a, c, payment, _ = held_payment(bank)
    bank.freeze(a if frozen == "sender" else c, analyst)
    alert_id = bank.alerts("NEW_PAYEE_LARGE")[0]["alert_id"]
    with pytest.raises(mysql.connector.Error) as e:
        bank.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", None))
    assert errno_of(e) == 5024
    assert bank.alerts("NEW_PAYEE_LARGE")[0]["status"] == "OPEN"   # nothing was decided
    assert status(bank, payment) == "HELD"


def test_a_held_payment_cannot_be_reversed(bank):
    analyst = bank.add_user("Vikram", "ANALYST")
    _, _, payment, _ = held_payment(bank)
    with pytest.raises(mysql.connector.Error) as e:
        bank.request(analyst, "REVERSE_TRANSFER", payment)
    assert errno_of(e) == 5045
    assert "never went through" in e.value.msg


def test_a_reversal_leaves_the_receivers_held_money_alone(bank):
    analyst, checker = bank.add_user("Vikram", "ANALYST"), bank.add_user("Sneha", "ANALYST")
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya", deposit=9000)
    payment = bank.transfer(a, b, 500)[0]                 # Priya now has Rs 9,500
    assert bank.withdraw(b, 9000)[1] == "HELD"            # Rs 9,009 of it is held
    with pytest.raises(mysql.connector.Error) as e:
        bank.decide(bank.request(analyst, "REVERSE_TRANSFER", payment), checker)
    assert errno_of(e) == 5046
    assert e.value.msg == ("The receiving wallet holds only Rs 491.00 after Rs 9,009.00 on hold, "
                           "not enough to reverse Rs 500.00")


# --------------------------------------------------------------------------- #
# How holds change the other rules
# --------------------------------------------------------------------------- #
def test_balance_drain_uses_the_available_balance(bank):
    a, _, _, _ = held_payment(bank)                       # Rs 10,000 of Rs 50,000 held
    bank.withdraw(a, 18000)                               # 45% of the Rs 40,000 available
    assert bank.alerts("BALANCE_DRAIN") == []
    withdrawal, result = bank.withdraw(a, 20000)          # 91% of the Rs 21,982 still free
    assert result == "HELD"
    assert bank.alerts("BALANCE_DRAIN")[0]["details"] == \
        "Takes 91% of the available balance of Rs 21,982.00"


def test_a_rejected_payment_does_not_make_the_recipient_known(bank):
    analyst = bank.add_user("Vikram", "ANALYST")
    _, a = bank.customer("Aarav", deposit=5500)
    _, c = bank.customer("Kabir")
    payment, result = bank.transfer(a, c, 5000)           # 91% of the balance: held
    assert result == "HELD"
    review(bank, payment, analyst, "CONFIRMED_FRAUD")
    unfreeze(bank, a)
    bank.set_clock(datetime.now() + timedelta(hours=25))
    bank.deposit(a, 10000)
    with pytest.raises(mysql.connector.Error) as e:       # still a new payee: the cap applies
        bank.transfer(a, c, 6000)
    assert errno_of(e) == 5032


# --------------------------------------------------------------------------- #
# REPEATED_ALERTS
# --------------------------------------------------------------------------- #
def velocity_then_spike(bank, dismiss_velocity=False):
    """Five Rs 100 payments raise VELOCITY (MEDIUM, completed). A Rs 2,000
    payment is then 20x the average: AMOUNT_SPIKE (MEDIUM)."""
    analyst = bank.add_user("Vikram", "ANALYST")
    _, a = bank.customer("Aarav", deposit=20000)
    _, b = bank.customer("Priya")
    for _ in range(5):
        bank.transfer(a, b, 100)
    if dismiss_velocity:
        alert_id = bank.alerts("VELOCITY")[0]["alert_id"]
        bank.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", None))
    return a, b, bank.transfer(a, b, 2000)


def test_two_different_rules_within_the_hour_hold_the_payment(bank):
    a, b, (spike, result) = velocity_then_spike(bank)
    assert result == "HELD"
    assert rules_on(bank, spike) == {"AMOUNT_SPIKE", "REPEATED_ALERTS"}
    repeated = bank.alerts("REPEATED_ALERTS")[0]
    assert repeated["severity"] == "HIGH"
    assert repeated["details"] == "2 different rules flagged this wallet within 60 minutes"
    # a payment that breaks no rule itself still goes through
    clean, result = bank.transfer(a, b, 100)
    assert result == "CREATED" and rules_on(bank, clean) == set()


def test_false_alarms_do_not_count_towards_repeated_alerts(bank):
    _, _, (spike, result) = velocity_then_spike(bank, dismiss_velocity=True)
    assert result == "CREATED"
    assert rules_on(bank, spike) == {"AMOUNT_SPIKE"}


def test_alerts_outside_the_window_do_not_count(bank):
    _, a = bank.customer("Aarav", deposit=20000)
    _, b = bank.customer("Priya")
    bank.set_clock(datetime.now() - timedelta(hours=2))
    for _ in range(5):
        bank.transfer(a, b, 100)                          # VELOCITY, two hours ago
    bank.reset_clock()
    spike, result = bank.transfer(a, b, 2000)
    assert result == "CREATED"
    assert rules_on(bank, spike) == {"AMOUNT_SPIKE"}


# --------------------------------------------------------------------------- #
# The ledger check
# --------------------------------------------------------------------------- #
def test_the_ledger_check_fails_a_transfer_with_no_lines_and_no_high_alert(bank):
    _, a = bank.customer("Aarav")
    bank.execute("INSERT INTO transfers (idempotency_key, from_account_id, to_account_id, amount) "
                 "VALUES ('written-by-hand', %s, %s, 100.00)", (bank.system_account, a))
    assert bank.verify()["Transfers whose ledger lines do not match them"] == "FAIL"


def test_the_ledger_check_fails_held_money_the_wallet_does_not_have(bank):
    a, _, _ = held_withdrawal(bank)
    bank.execute("UPDATE accounts SET balance = 100.00 WHERE account_id = %s", (a,))
    assert bank.verify()["Wallets whose held payments exceed their balance"] == "FAIL"
