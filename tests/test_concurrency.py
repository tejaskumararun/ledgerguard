"""Concurrency tests: simultaneous transfers must never lose or create money.

Each thread uses its own connection. The workload mixes payments (opposite
directions at the same time, on purpose), deposits and withdrawals, which also
lock the shared FEES account, to show that locking every account in ascending
id order prevents deadlocks. The last test races alert reviews, reversals and
unfreezes against transfers on the same wallets: every procedure takes its
locks in one order (approval request, then wallets, then alerts). The last two
race the release of payments held for review.

Run:  pytest tests/test_concurrency.py -v
"""
import random
import threading
from datetime import datetime, timedelta
from decimal import Decimal

import mysql.connector

from conftest import Bank, connect

THREADS = 20
TRANSFERS_PER_THREAD = 25
WALLETS = 10
OUTCOMES = {5006: "insufficient", 5030: "limited", 5031: "limited", 5032: "limited",
            1213: "deadlock"}


def test_parallel_transfers_keep_the_books_exact(bank):
    wallets = [bank.customer(f"User {i}", deposit=1000)[1] for i in range(WALLETS)]

    rng = random.Random(42)
    plans = []
    for _ in range(THREADS):
        jobs = []
        while len(jobs) < TRANSFERS_PER_THREAD:
            kind = rng.choices(["pay", "withdraw", "deposit"], weights=[6, 2, 2])[0]
            a, b = rng.sample(wallets, 2)
            jobs.append((kind, a, b, rng.randint(1, 400)))
        plans.append(jobs)

    counts = {"created": 0, "insufficient": 0, "limited": 0, "deadlock": 0}
    unexpected = []
    guard = threading.Lock()

    def worker(jobs):
        conn = connect()
        teller = Bank(conn)
        for kind, a, b, amount in jobs:
            try:
                if kind == "pay":
                    teller.transfer(a, b, amount)
                elif kind == "withdraw":
                    teller.withdraw(a, amount)
                else:
                    teller.deposit(a, amount)
                outcome = "created"
            except mysql.connector.Error as e:
                outcome = OUTCOMES.get(e.errno)
                if outcome is None:
                    with guard:
                        unexpected.append((e.errno, e.msg))
                    continue
            with guard:
                counts[outcome] += 1
        conn.close()

    threads = [threading.Thread(target=worker, args=(jobs,)) for jobs in plans]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    print(f"\n{counts}")
    assert unexpected == []
    assert counts["deadlock"] == 0
    assert sum(counts.values()) == THREADS * TRANSFERS_PER_THREAD
    assert set(bank.verify().values()) == {"PASS"}          # every line, balance and total adds up
    assert all(bank.balance(w) >= 0 for w in wallets)
    assert bank.balance(bank.fees_account) == bank.scalar(
        "SELECT SUM(fee) FROM v_transfer_details WHERE status = 'COMPLETED'")
    assert bank.scalar("SELECT COUNT(*) FROM transfers") == WALLETS + counts["created"]


def test_simultaneous_retries_pay_once(bank):
    _, a = bank.customer("Aarav", deposit=1000)
    _, b = bank.customer("Priya")
    start = threading.Barrier(8)
    outcomes = []
    guard = threading.Lock()

    def worker():
        conn = connect()
        teller = Bank(conn)
        start.wait()
        try:
            result = teller.transfer(a, b, 100, key="same-request-key")[1]
        except mysql.connector.Error as e:
            result = e.errno
        with guard:
            outcomes.append(result)
        conn.close()

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == ["CREATED"] + ["REPLAYED"] * 7
    assert bank.balance(a) == Decimal("900.00")


def test_reviews_and_reversals_race_transfers_without_deadlocks(bank):
    wallets = [bank.customer(f"User {i}", deposit=20000)[1] for i in range(8)]
    maker, checker = bank.add_user("Vikram", "ANALYST"), bank.add_user("Sneha", "ANALYST")
    # plenty of alerts to review, and no caps in the way of the payments
    bank.execute("UPDATE policies SET policy_value = 0 WHERE policy_code = 'NEW_PAYEE_COOLING_HOURS'")
    bank.execute("UPDATE policies SET policy_value = 9999999 WHERE policy_code = 'DEFAULT_DAILY_LIMIT'")
    bank.execute("UPDATE fraud_rules SET amount_threshold = 1 "
                 "WHERE rule_code IN ('AMOUNT_SPIKE', 'NEW_PAYEE_LARGE', 'BALANCE_DRAIN')")
    bank.execute("UPDATE fraud_rules SET factor = 0.05 WHERE rule_code = 'BALANCE_DRAIN'")
    bank.execute("UPDATE fraud_rules SET factor = 1.2, count_threshold = 1 WHERE rule_code = 'AMOUNT_SPIKE'")
    # only the balance drain holds payments here: most complete (so there is
    # something to reverse), and the bigger ones wait for a release
    bank.execute("UPDATE fraud_rules SET severity = 'MEDIUM' "
                 "WHERE rule_code IN ('NEW_PAYEE_LARGE', 'REPEATED_ALERTS')")

    # frozen, short of money, already decided, reversing a payment still on hold,
    # releasing a held payment while a wallet is frozen
    expected = {5004, 5005, 5006, 5021, 5024, 5045, 5046, 5049}
    payments, counts, unexpected = [], {"ok": 0, "refused": 0, "deadlock": 0}, []
    guard = threading.Lock()

    def worker(seed):
        rng = random.Random(seed)
        conn = connect()
        teller = Bank(conn)
        for _ in range(30):
            kind = rng.choices(["pay", "withdraw", "reverse", "review"], weights=[5, 2, 1, 2])[0]
            try:
                if kind == "pay":
                    t = teller.transfer(*rng.sample(wallets, 2), rng.randint(1, 900))[0]
                    with guard:
                        payments.append(t)
                elif kind == "withdraw":
                    teller.withdraw(rng.choice(wallets), rng.randint(1, 900))
                elif kind == "reverse":
                    with guard:
                        t = payments.pop(rng.randrange(len(payments))) if payments else None
                    if t is None:
                        continue
                    teller.decide(teller.request(maker, "REVERSE_TRANSFER", t), checker)
                else:
                    # half the time, an alert on a payment on hold, so some get released
                    on_hold = rng.random() < 0.5
                    alert = teller.scalar("SELECT a.alert_id FROM fraud_alerts a "
                                          "JOIN v_transfer_details d ON d.transfer_id = a.transfer_id "
                                          "WHERE a.status = 'OPEN' AND (%s = 0 OR d.status = 'HELD') "
                                          "ORDER BY RAND() LIMIT 1", (int(on_hold),))
                    if alert is None:
                        continue
                    confirm = rng.random() < 0.3
                    teller.call("sp_review_alert", (alert, rng.choice([maker, checker]),
                                                    "CONFIRMED_FRAUD" if confirm else "FALSE_ALARM", None))
                    if confirm:              # unfreeze again so the payments keep flowing
                        wallet = teller.scalar("SELECT t.from_account_id FROM fraud_alerts a "
                                               "JOIN transfers t USING (transfer_id) WHERE a.alert_id = %s",
                                               (alert,))
                        teller.decide(teller.request(maker, "UNFREEZE_WALLET", wallet), checker)
                outcome = "ok"
            except mysql.connector.Error as e:
                outcome = "deadlock" if e.errno == 1213 else "refused" if e.errno in expected else None
                if outcome is None:
                    with guard:
                        unexpected.append((e.errno, e.msg))
                    continue
            with guard:
                counts[outcome] += 1
        conn.close()

    threads = [threading.Thread(target=worker, args=(seed,)) for seed in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    print(f"\n{counts}")
    assert unexpected == []
    assert counts["deadlock"] == 0
    assert bank.scalar("SELECT COUNT(*) FROM transfers WHERE reverses_transfer_id IS NOT NULL") > 0
    assert bank.scalar("SELECT COUNT(*) FROM fraud_alerts WHERE status <> 'OPEN'") > 0
    # the HIGH thresholds above put many payments on hold; some were released mid-race
    assert bank.scalar("SELECT COUNT(DISTINCT a.transfer_id) FROM fraud_alerts a "
                       "JOIN ledger_entries le ON le.transfer_id = a.transfer_id "
                       "WHERE a.severity = 'HIGH'") > 0
    assert set(bank.verify().values()) == {"PASS"}
    assert all(bank.balance(w) >= 0 for w in wallets)
    assert bank.balance(bank.fees_account) == bank.scalar(
        "SELECT SUM(fee) FROM v_transfer_details WHERE status = 'COMPLETED'")


def test_clearing_one_payments_alerts_at_once_releases_it_exactly_once(bank):
    """Each held payment has three alerts, and three analysts dismiss them at
    the same moment. They take turns on the wallet locks; only the last one
    sees no open alert left, so the ledger lines are written exactly once."""
    analysts = [bank.add_user(f"Analyst {i}", "ANALYST") for i in range(3)]
    payments = []
    for i in range(10):
        ua, a = bank.customer(f"Sender {i}", deposit=12000)
        _, c = bank.customer(f"Receiver {i}")
        bank.add_payee(ua, c, "Payee", added_at=datetime.now() - timedelta(days=2))
        payments.append(bank.transfer(a, c, 11000))       # new payee, drain, repeated: held
    assert {result for _, result in payments} == {"HELD"}
    alerts = bank.rows("SELECT alert_id FROM fraud_alerts ORDER BY alert_id")
    assert len(alerts) == 30

    start = threading.Barrier(len(alerts))
    errors, guard = [], threading.Lock()

    def worker(alert_id, analyst):
        conn = connect()
        try:
            teller = Bank(conn)
            start.wait()
            teller.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", None))
        except mysql.connector.Error as e:
            with guard:
                errors.append((e.errno, e.msg))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(row["alert_id"], analysts[n % 3]))
               for n, row in enumerate(alerts)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    for transfer_id, _ in payments:
        assert bank.scalar("SELECT COUNT(*) FROM ledger_entries WHERE transfer_id = %s",
                           (transfer_id,)) == 2
    assert set(bank.verify().values()) == {"PASS"}


def test_a_release_racing_the_senders_payments_never_spends_held_money(bank):
    """Aarav has Rs 10,000, of which Rs 9,009 is held (a Rs 9,000 withdrawal and
    its Rs 9 fee). While an analyst releases it, eight of his payments of Rs 300
    try to spend the Rs 991 that is free. Whichever order they run in, exactly
    three fit, and the release still finds its money there."""
    analyst = bank.add_user("Vikram", "ANALYST")
    _, a = bank.customer("Aarav", deposit=10000)
    _, b = bank.customer("Priya")
    bank.execute("UPDATE fraud_rules SET count_threshold = 100 WHERE rule_code = 'VELOCITY'")
    assert bank.withdraw(a, 9000)[1] == "HELD"
    alert_id = bank.alerts("BALANCE_DRAIN")[0]["alert_id"]

    start = threading.Barrier(9)
    outcomes, guard = [], threading.Lock()

    def pay():
        conn = connect()
        teller = Bank(conn)
        start.wait()
        try:
            result = teller.transfer(a, b, 300)[1]
        except mysql.connector.Error as e:
            result = e.errno
        with guard:
            outcomes.append(result)
        conn.close()

    def release():
        conn = connect()
        teller = Bank(conn)
        start.wait()
        try:
            teller.call("sp_review_alert", (alert_id, analyst, "FALSE_ALARM", None))
            result = "RELEASED"
        except mysql.connector.Error as e:
            result = e.errno
        with guard:
            outcomes.append(result)
        conn.close()

    threads = [threading.Thread(target=pay) for _ in range(8)] + [threading.Thread(target=release)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes, key=str) == sorted(["CREATED"] * 3 + [5006] * 5 + ["RELEASED"], key=str)
    assert bank.balance(a) == Decimal("91.00")
    assert bank.balance(b) == Decimal("900.00")
    assert set(bank.verify().values()) == {"PASS"}
