"""Tests for the four industry features: fees as a third ledger leg, user limits
with a delayed raise, the new-payee cooling cap, reversals, and maker-checker
approvals (with freezing and unfreezing).

Run:  pytest tests/test_features.py -v
"""
import threading
from datetime import datetime, timedelta
from decimal import Decimal

import mysql.connector
import pytest

from conftest import Bank, connect

D = Decimal
CHECK_FAILED = {3819, 4025}   # MySQL, MariaDB (XAMPP)
LATER = timedelta(hours=25)


def errno_of(excinfo):
    return excinfo.value.errno


def raises(errno, fn, *args, **kwargs):
    with pytest.raises(mysql.connector.Error) as e:
        fn(*args, **kwargs)
    assert errno_of(e) == errno, e.value.msg
    return e.value.msg


@pytest.fixture
def staff(bank):
    """Two analysts and two admins, so there is always a second person."""
    return dict(analyst1=bank.add_user("Vikram", role="ANALYST"),
                analyst2=bank.add_user("Sneha", role="ANALYST"),
                admin1=bank.add_user("Meera", role="ADMIN"),
                admin2=bank.add_user("Arjun", role="ADMIN"))


# --------------------------------------------------------------------------- #
# Fees: a third ledger line
# --------------------------------------------------------------------------- #
def test_withdrawal_fee_is_a_tenth_of_a_percent_up_to_25(bank):
    _, a = bank.customer("Aarav", deposit=50000)
    bank.execute("UPDATE policies SET policy_value = 50000 "      # room for one above the cap
                 "WHERE policy_code = 'DEFAULT_PER_TRANSFER_LIMIT'")
    withdrawals = [bank.withdraw(a, amount)[0] for amount in (4, 2000, 40000)]
    fees = [bank.scalar("SELECT fee FROM transfers WHERE transfer_id = %s", (t,)) for t in withdrawals]
    assert fees == [D("0.00"), D("2.00"), D("25.00")]             # rounds to nothing, 0.1%, capped
    assert bank.scalar("SELECT COUNT(*) FROM ledger_entries WHERE transfer_id = %s",
                       (withdrawals[0],)) == 2                     # no fee, no fee line
    assert bank.balance(bank.fees_account) == D("27.00")
    assert bank.balance(a) == D("50000.00") - D("42004.00") - D("27.00")
    assert set(bank.verify().values()) == {"PASS"}


def test_a_withdrawal_has_three_ledger_lines(bank):
    _, a = bank.customer("Aarav", deposit=5000)
    t = bank.withdraw(a, 2000)[0]
    lines = bank.rows("SELECT line_no, account_id, amount FROM ledger_entries "
                      "WHERE transfer_id = %s ORDER BY line_no", (t,))
    assert [(r["line_no"], r["account_id"], r["amount"]) for r in lines] == [
        (1, a, D("-2002.00")),                        # DEBIT: amount plus fee
        (2, bank.system_account, D("2000.00")),       # CREDIT: the outside bank
        (3, bank.fees_account, D("2.00")),            # CREDIT: the fee
    ]


def test_payments_and_deposits_have_no_fee(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    t = bank.transfer(a, b, 300)[0]
    assert bank.scalar("SELECT COUNT(*) FROM ledger_entries WHERE transfer_id = %s", (t,)) == 2
    assert bank.balance(bank.fees_account) == 0


def test_withdrawal_needs_the_amount_plus_the_fee(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    msg = raises(5006, bank.withdraw, a, 1000)
    assert msg == "Insufficient funds for the amount plus the Rs 1.00 fee"
    bank.withdraw(a, 999)                        # Rs 999 plus a Rs 1.00 fee
    assert bank.balance(a) == 0


# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #
def test_default_per_transfer_limit_is_25000(bank):
    _, a = bank.customer("Aarav", deposit=60000)
    msg = raises(5030, bank.withdraw, a, 25001)
    assert msg == "Above your per-transfer limit of Rs 25,000.00"
    bank.withdraw(a, 25000)


def test_daily_limit_counts_the_last_24_hours(bank):
    _, a = bank.customer("Aarav", deposit=90000)
    bank.withdraw(a, 25000)
    bank.withdraw(a, 25000)                      # Rs 50,000 sent: the default daily limit
    raises(5031, bank.withdraw, a, 1)
    bank.set_clock(datetime.now() + LATER)
    bank.withdraw(a, 1)                          # a day later there is room again
    bank.reset_clock()


def test_limits_do_not_apply_to_deposits(bank):
    ua, a = bank.customer("Aarav")
    bank.set_limit(a, ua, "PER_TRANSFER", 100)
    bank.deposit(a, 5000)
    assert bank.balance(a) == D("5000.00")


def test_lowering_a_limit_applies_at_once(bank):
    ua, a = bank.customer("Aarav", deposit=10000)
    before = datetime.now()
    effective = bank.set_limit(a, ua, "PER_TRANSFER", 2000)
    assert effective <= datetime.now() + timedelta(seconds=1) and effective >= before - timedelta(seconds=1)
    msg = raises(5030, bank.withdraw, a, 2500)
    assert msg == "Above your per-transfer limit of Rs 2,000.00"


def test_raising_a_limit_waits_24_hours(bank):
    ua, a = bank.customer("Aarav", deposit=20000)
    bank.set_limit(a, ua, "PER_TRANSFER", 2000)
    effective = bank.set_limit(a, ua, "PER_TRANSFER", 10000)
    assert timedelta(hours=23, minutes=59) < effective - datetime.now() <= timedelta(hours=24)
    limit = bank.limit(a, "PER_TRANSFER")
    assert (limit["effective_amount"], limit["pending_amount"]) == (D("2000.00"), D("10000.00"))
    raises(5030, bank.withdraw, a, 5000)
    bank.set_clock(datetime.now() + LATER)
    bank.withdraw(a, 5000)
    bank.reset_clock()


def test_lowering_cancels_a_pending_raise(bank):
    ua, a = bank.customer("Aarav", deposit=20000)
    bank.set_limit(a, ua, "PER_TRANSFER", 2000)
    bank.set_limit(a, ua, "PER_TRANSFER", 10000)   # pending
    bank.set_limit(a, ua, "PER_TRANSFER", 1000)    # the newest request wins
    bank.set_clock(datetime.now() + LATER)
    raises(5030, bank.withdraw, a, 1500)
    bank.reset_clock()
    assert bank.limit(a, "PER_TRANSFER")["pending_amount"] is None


def test_only_the_owner_can_set_limits(bank):
    ua, a = bank.customer("Aarav")
    ub, _ = bank.customer("Priya")
    raises(5041, bank.set_limit, a, ub, "DAILY", 1000)
    raises(5033, bank.set_limit, a, ua, "WEEKLY", 1000)
    raises(5033, bank.set_limit, a, ua, "DAILY", 0)


def test_limit_changes_are_audited(bank):
    ua, a = bank.customer("Aarav")
    bank.set_limit(a, ua, "DAILY", 10000)
    log = bank.rows("SELECT * FROM audit_log WHERE table_name = 'wallet_limits'")
    assert [(r["column_name"], r["old_value"], r["new_value"], r["actor_user_id"]) for r in log] \
        == [("DAILY.current_amount", "50000.00", "10000.00", ua)]


# --------------------------------------------------------------------------- #
# New-payee cooling cap
# --------------------------------------------------------------------------- #
def test_new_recipient_is_capped_at_5000_for_24_hours(bank):
    _, a = bank.customer("Aarav", deposit=20000)
    _, c = bank.customer("Kabir")
    bank.transfer(a, c, 4000)
    msg = raises(5032, bank.transfer, a, c, 1500)
    assert msg == "New recipient: at most Rs 5,000.00 in the first 24 hours (Rs 1,000.00 left)"
    bank.transfer(a, c, 1000)                    # exactly the cap
    bank.set_clock(datetime.now() + LATER)
    bank.transfer(a, c, 5000)                    # the cooling period is over
    bank.reset_clock()


def test_payee_saved_a_day_ahead_is_not_capped(bank):
    ua, a = bank.customer("Aarav", deposit=20000)
    _, c = bank.customer("Kabir")
    bank.add_payee(ua, c, "Kabir", added_at=datetime.now() - LATER)
    bank.transfer(a, c, 8000)


def test_payee_saved_just_now_is_capped(bank):
    ua, a = bank.customer("Aarav", deposit=20000)
    _, c = bank.customer("Kabir")
    bank.add_payee(ua, c, "Kabir")
    raises(5032, bank.transfer, a, c, 8000)


# --------------------------------------------------------------------------- #
# Reversals, approved by a second person
# --------------------------------------------------------------------------- #
def test_reversal_needs_a_second_person_and_restores_both_wallets(bank, staff):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    payment = bank.transfer(a, b, 600)[0]
    req = bank.request(staff["analyst1"], "REVERSE_TRANSFER", payment, reason="Paid by mistake")
    raises(5044, bank.decide, req, staff["analyst1"])          # no self-approval
    reversal = bank.decide(req, staff["analyst2"], note="Checked with both customers")

    assert (bank.balance(a), bank.balance(b)) == (D("1000.00"), D("0.00"))
    row = bank.rows("SELECT * FROM v_transfer_details WHERE transfer_id = %s", (reversal,))[0]
    assert (row["transfer_type"], row["reverses_transfer_id"], row["amount"]) == \
        ("REVERSAL", payment, D("600.00"))
    assert bank.approval(req)["status"] == "APPROVED"
    assert bank.approval(req)["decided_by"] == staff["analyst2"]
    assert set(bank.verify().values()) == {"PASS"}


def test_reversals_raise_no_alerts_and_ignore_limits(bank, staff):
    ua, a = bank.customer("Aarav", deposit=5000)
    ub, b = bank.customer("Priya")
    payment = bank.transfer(a, b, 4000)[0]
    bank.set_limit(b, ub, "PER_TRANSFER", 100)                  # b could not send this back itself
    bank.decide(bank.request(staff["analyst1"], "REVERSE_TRANSFER", payment), staff["analyst2"])
    assert bank.balance(a) == D("5000.00")
    assert bank.alerts() == []


def test_reversal_works_even_when_both_wallets_are_frozen(bank, staff):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    payment = bank.transfer(a, b, 500)[0]
    bank.freeze(a, staff["analyst1"])
    bank.freeze(b, staff["analyst1"])
    bank.decide(bank.request(staff["analyst1"], "REVERSE_TRANSFER", payment), staff["analyst2"])
    assert bank.balance(a) == D("1000.00")


def test_reversal_refused_when_the_receiver_spent_the_money(bank, staff):
    _, a = bank.customer("Aarav", deposit=5000)
    _, b = bank.customer("Priya")
    payment = bank.transfer(a, b, 4000)[0]
    bank.withdraw(b, 3500)                                      # the mule cashes out
    req = bank.request(staff["analyst1"], "REVERSE_TRANSFER", payment)
    msg = raises(5046, bank.decide, req, staff["analyst2"])
    assert msg == "The receiving wallet holds only Rs 496.50, not enough to reverse Rs 4,000.00"
    assert bank.approval(req)["status"] == "PENDING"            # rolled back; can still be rejected
    bank.decide(req, staff["analyst2"], "REJECT", note="Funds gone; refer to the bank")
    assert bank.approval(req)["status"] == "REJECTED"


def test_only_a_wallet_to_wallet_payment_can_be_reversed_once(bank, staff):
    maker, checker = staff["analyst1"], staff["analyst2"]
    _, a = bank.customer("Aarav")
    _, b = bank.customer("Priya")
    deposit = bank.deposit(a, 5000)[0]
    withdrawal = bank.withdraw(a, 100)[0]
    payment = bank.transfer(a, b, 300)[0]
    raises(5045, bank.request, maker, "REVERSE_TRANSFER", deposit)
    raises(5045, bank.request, maker, "REVERSE_TRANSFER", withdrawal)
    raises(5047, bank.request, maker, "REVERSE_TRANSFER", 999999)
    req = bank.request(maker, "REVERSE_TRANSFER", payment)
    raises(5045, bank.request, maker, "REVERSE_TRANSFER", payment)   # already waiting
    reversal = bank.decide(req, checker)
    raises(5045, bank.request, maker, "REVERSE_TRANSFER", payment)   # already reversed
    raises(5045, bank.request, maker, "REVERSE_TRANSFER", reversal)  # a reversal is not a payment


# --------------------------------------------------------------------------- #
# Maker-checker rules
# --------------------------------------------------------------------------- #
def test_customers_cannot_request_or_decide(bank, staff):
    uc, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    payment = bank.transfer(a, b, 100)[0]
    raises(5041, bank.request, uc, "REVERSE_TRANSFER", payment)
    req = bank.request(staff["analyst1"], "REVERSE_TRANSFER", payment)
    raises(5041, bank.decide, req, uc)


def test_a_request_needs_a_reason_and_a_known_type(bank, staff):
    raises(5040, bank.request, staff["analyst1"], "UPDATE_RULE", 1, "severity", "HIGH", reason="  ")
    raises(5040, bank.request, staff["analyst1"], "DELETE_EVERYTHING", 1)


def test_a_decided_request_cannot_change(bank, staff):
    req = bank.request(staff["analyst1"], "UPDATE_RULE", 1, "severity", "HIGH")
    bank.decide(req, staff["analyst2"])
    raises(5043, bank.decide, req, staff["admin1"])
    raises(5012, bank.execute, "UPDATE approval_requests SET decision_note = 'edited'")
    raises(5012, bank.execute, "DELETE FROM approval_requests")


def test_self_approval_is_blocked_even_bypassing_the_procedures(bank, staff):
    req = bank.request(staff["analyst1"], "UPDATE_RULE", 1, "severity", "HIGH")
    with pytest.raises(mysql.connector.Error) as e:
        bank.execute("UPDATE approval_requests SET status = 'APPROVED', decided_by = requested_by, "
                     "decided_at = NOW(6) WHERE approval_id = %s", (req,))
    assert errno_of(e) in CHECK_FAILED                           # chk_approvals_four_eyes


def test_rejecting_changes_nothing(bank, staff):
    req = bank.request(staff["analyst1"], "UPDATE_RULE", 1, "severity", "LOW")
    bank.decide(req, staff["analyst2"], "REJECT", note="Keep it at MEDIUM")
    assert bank.scalar("SELECT severity FROM fraud_rules WHERE rule_id = 1") == "MEDIUM"


def test_rule_change_applies_only_after_approval(bank, staff):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    velocity = bank.scalar("SELECT rule_id FROM fraud_rules WHERE rule_code = 'VELOCITY'")
    req = bank.request(staff["analyst1"], "UPDATE_RULE", velocity, "count_threshold", "3")
    assert bank.scalar("SELECT count_threshold FROM fraud_rules WHERE rule_id = %s", (velocity,)) == 5
    bank.decide(req, staff["analyst2"])
    for _ in range(3):
        bank.transfer(a, b, 10)
    assert len(bank.alerts("VELOCITY")) == 1
    log = bank.rows("SELECT * FROM audit_log WHERE table_name = 'fraud_rules'")
    assert [(r["column_name"], r["old_value"], r["new_value"], r["actor_user_id"]) for r in log] \
        == [("count_threshold", "5", "3", staff["analyst2"])]


def test_invalid_rule_values_are_refused(bank, staff):
    drain = bank.scalar("SELECT rule_id FROM fraud_rules WHERE rule_code = 'BALANCE_DRAIN'")
    raises(5048, bank.request, staff["analyst1"], "UPDATE_RULE", drain, "factor", "abc")
    raises(5048, bank.request, staff["analyst1"], "UPDATE_RULE", drain, "rule_code", "X")
    req = bank.request(staff["analyst1"], "UPDATE_RULE", drain, "factor", "1.50")
    with pytest.raises(mysql.connector.Error) as e:                 # a drain share above 1
        bank.decide(req, staff["analyst2"])
    assert errno_of(e) in CHECK_FAILED
    assert bank.approval(req)["status"] == "PENDING"


def test_policy_change_needs_an_admin_to_approve(bank, staff):
    _, a = bank.customer("Aarav", deposit=5000)
    fee_min = bank.scalar("SELECT policy_id FROM policies WHERE policy_code = 'WITHDRAWAL_FEE_MIN'")
    req = bank.request(staff["analyst1"], "UPDATE_POLICY", fee_min, None, "10")
    raises(5041, bank.decide, req, staff["analyst2"])
    bank.decide(req, staff["admin1"])
    t = bank.withdraw(a, 100)[0]
    assert bank.scalar("SELECT fee FROM transfers WHERE transfer_id = %s", (t,)) == D("10.00")
    log = bank.rows("SELECT record_id, column_name, old_value, new_value, actor_user_id "
                    "FROM audit_log WHERE table_name = 'policies'")
    assert [(r["record_id"], r["column_name"], r["old_value"], r["new_value"], r["actor_user_id"])
            for r in log] == [(fee_min, "policy_value", "0.00", "10.00", staff["admin1"])]


def test_policy_change_cannot_put_the_minimum_fee_above_the_maximum(bank, staff):
    fee_min = bank.scalar("SELECT policy_id FROM policies WHERE policy_code = 'WITHDRAWAL_FEE_MIN'")
    req = bank.request(staff["analyst1"], "UPDATE_POLICY", fee_min, None, "30")
    raises(5048, bank.decide, req, staff["admin1"])
    assert bank.scalar("SELECT policy_value FROM policies WHERE policy_id = %s", (fee_min,)) == D("0.00")


def test_role_change_needs_an_admin_and_not_yourself(bank, staff):
    newcomer, _ = bank.customer("Divya")
    raises(5041, bank.request, staff["analyst1"], "CHANGE_ROLE", staff["analyst1"], None, "ADMIN")
    raises(5048, bank.request, staff["analyst1"], "CHANGE_ROLE", newcomer, None, "CUSTOMER")
    req = bank.request(staff["analyst1"], "CHANGE_ROLE", newcomer, None, "ANALYST")
    raises(5041, bank.decide, req, staff["analyst2"])
    bank.decide(req, staff["admin2"])
    assert bank.scalar("SELECT role FROM users WHERE user_id = %s", (newcomer,)) == "ANALYST"
    log = bank.rows("SELECT record_id, column_name, old_value, new_value, actor_user_id "
                    "FROM audit_log WHERE table_name = 'users'")
    assert [(r["record_id"], r["column_name"], r["old_value"], r["new_value"], r["actor_user_id"])
            for r in log] == [(newcomer, "role", "CUSTOMER", "ANALYST", staff["admin2"])]


# --------------------------------------------------------------------------- #
# Freezing is instant; unfreezing needs two people
# --------------------------------------------------------------------------- #
def test_owner_can_freeze_but_only_two_staff_can_unfreeze(bank, staff):
    ua, a = bank.customer("Aarav", deposit=1000)
    ub, _ = bank.customer("Priya")
    raises(5041, bank.freeze, a, ub)                            # not your wallet
    bank.freeze(a, ua)                                          # "I lost my phone"
    assert bank.status(a) == "FROZEN"
    req = bank.request(staff["analyst1"], "UNFREEZE_WALLET", a, reason="Customer verified by phone")
    bank.decide(req, staff["analyst2"])
    assert bank.status(a) == "ACTIVE"
    log = bank.rows("SELECT new_value, actor_user_id FROM audit_log WHERE table_name = 'accounts' "
                    "ORDER BY audit_id")
    assert [(r["new_value"], r["actor_user_id"]) for r in log] == \
        [("FROZEN", ua), ("ACTIVE", staff["analyst2"])]


def test_unfreeze_request_needs_a_frozen_wallet(bank, staff):
    _, a = bank.customer("Aarav")
    raises(5049, bank.request, staff["analyst1"], "UNFREEZE_WALLET", a)


def test_two_checkers_racing_only_one_wins(bank, staff):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    payment = bank.transfer(a, b, 500)[0]
    req = bank.request(staff["analyst1"], "REVERSE_TRANSFER", payment)
    start = threading.Barrier(2)
    outcomes = []

    def checker(user_id):
        conn = connect()
        start.wait()
        try:
            Bank(conn).decide(req, user_id)
            outcomes.append("APPROVED")
        except mysql.connector.Error as e:
            outcomes.append(e.errno)
        conn.close()

    threads = [threading.Thread(target=checker, args=(u,)) for u in (staff["analyst2"], staff["admin1"])]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes, key=str) == sorted([5043, "APPROVED"], key=str)
    assert bank.scalar("SELECT COUNT(*) FROM transfers WHERE reverses_transfer_id = %s", (payment,)) == 1
    assert bank.balance(a) == D("1000.00")
