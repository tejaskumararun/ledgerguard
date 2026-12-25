# LedgerGuard

A digital wallet where every rupee moves through ACID stored procedures, every transfer is checked against spending limits before it happens and fraud rules as it is recorded, sensitive changes need two people, and history cannot be edited.

Built on MySQL (triggers, stored procedures, window functions, recursive queries) with a Python FastAPI web app.

## What it does

- **Double-entry ledger.** Every transfer writes a debit and one or two credits that cancel out, so the whole ledger always sums to zero. A withdrawal's fee is a third ledger line into a fees account. Wallet balances are a cache kept in step by a trigger and checked on demand.
- **Safe under concurrency.** Every procedure takes its locks in one global order: approval request, then wallets by ascending id, then alerts. The test suite fires 500 simultaneous payments, withdrawals and deposits from 20 threads, then races alert reviews, reversals and unfreezes against payments, and checks that not one rupee is lost or created, fees add up, and no deadlock occurs.
- **No double payments.** Every payment request carries a unique key. A retry, even eight arriving at once, returns the original transfer instead of paying again.
- **Spending limits.** Each wallet has a per-transfer and a daily limit. Lowering one applies at once; raising one waits 24 hours, so a thief cannot raise it and empty the wallet. A new payee can receive at most ₹5,000 in its first 24 hours. Defaults, fees and delays live in a `policies` table.
- **Real-time fraud rules.** A trigger checks each transfer for velocity, amount spikes, large first payments to a new payee, balance drains, and repeated alerts (two different rules on one wallet within an hour), and raises alerts in the same transaction. Analysts confirm or dismiss alerts, and confirming fraud freezes the wallet.
- **Suspicious payments wait for a person.** A payment that raises a HIGH alert is held: it is recorded, but no money moves, and the sender sees it reserved in their wallet. A false alarm releases it; confirmed fraud stops it for good. No extra account or status column: the money stays in the sender's wallet, and the status is derived from the ledger (no lines yet means on hold).
- **Maker-checker approvals.** Unfreezing a wallet, reversing a payment, and changing a fraud rule, a policy or a user's role need a second person. A CHECK constraint makes self-approval impossible even outside the procedures, and when two checkers decide one request at once, exactly one wins.
- **Reversals, not edits.** A wrong payment is undone by a new transfer linked to it, at most once. The original is never changed.
- **Tamper-resistant history.** Transfers, ledger entries and the audit log are append-only, and a decided approval can never change. Changes to roles, wallet status, limits, rules, policies and alert decisions are logged with old values, new values and who made them.
- **Least-privilege app login.** The web app's database user cannot write balances, transfers, ledger rows, limits, rules, policies, roles or approvals directly, so even an SQL-injection bug could not change a balance without a ledger entry or rewrite history. The procedures trust only the user ids the app passes from the login session.

## Design

- 11 tables in BCNF, 2 views, 16 triggers, 9 stored procedures.
- ER model: `docs/er-diagram.png`. Relational schema: `docs/schema-diagram.png`. Mapping and normalization: `docs/PROPOSAL.md`.
- The proposal is kept as submitted. Since then the withdrawal fee has changed from 0.5% (at least ₹5, at most ₹25) to 0.1% with no minimum (still at most ₹25).

## Quick start

On Ubuntu or WSL, install MySQL first and set a root password (choose your own in place of `<your-password>`):

```bash
sudo apt update && sudo apt install -y mysql-server
sudo service mysql start
sudo mysql -e "ALTER USER 'root'@'localhost' IDENTIFIED WITH caching_sha2_password BY '<your-password>'; FLUSH PRIVILEGES;"
```

Then, from the project folder:

```
mysql -u root -p -e "source db/schema.sql"
mysql -u root -p -e "source db/seed.sql"       # demo data; every demo password is demo1234
pip install -r requirements.txt
pytest tests -q                                 # set LG_TEST_DB_PASSWORD first
```

Full setup, running the app, every page and troubleshooting: `USAGE.md`. Implementation spec: `docs/SPEC.md`.

## Status

| Part | Status |
| --- | --- |
| Database layer (`db/`) | Done: 109 tests passing on MySQL 8.0. Before milestone 5, 69 of the then 87 passed on MariaDB 10.11 (all but the privilege tests) |
| Web app (`app/`) | Done: customer and staff screens, 304 web tests in `tests/web/` (MySQL 8.0; not yet run on MariaDB) |
| Race demonstration (`scripts/race_test.py`) | Done: the naive design created money in 10 of 10 runs (median ₹5,152.53 of ₹10,000 with no think time); LedgerGuard ₹0.00 in 5 of 5. Results in `docs/race-result.md` |
| Payments held for review (milestone 5) | Done: HIGH alerts hold the payment until an analyst releases or stops it; 19 database tests, 2 concurrency races and 12 web tests. In all, 430 tests pass on MySQL 8.0 (MariaDB not re-run since this milestone) |
