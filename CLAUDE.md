# LedgerGuard: notes for Claude Code

A web-based digital wallet with a double-entry ledger, ACID transfers, real-time fraud rules as MySQL triggers, spending limits, maker-checker approvals and an append-only audit log. It is my DBMS course project, and later the transaction source for my fraud-detection ML project (placement plan P2).

- **Done and tested:** the database layer in `db/` (11 tables, 2 views, 16 triggers, 9 procedures, 5 fraud rules) with 109 tests in `tests/`; the FastAPI web app in `app/` (customer and staff screens, milestones 2 and 3) with 302 web tests in `tests/web/`, including an end-to-end run of the demo (`tests/web/test_demo.py`); the race demonstration `scripts/race_test.py` (milestone 4, 17 tests); and payments held for review (milestone 5: a HIGH alert holds the payment until an analyst decides).
- **To do:** review the report and rehearse the demo. The full spec is `docs/SPEC.md`; the approved proposal is `docs/PROPOSAL.md` (a submitted copy: don't edit it).
- **Me:** 5th-semester B.Tech AI/ML student. I'm building to learn, and I must be able to explain every line in a viva and in placement interviews.

## How to work with me

- Teach while building: before writing code, explain the idea and the trade-off in a few sentences. Keep each step small enough to finish in one sitting.
- Database logic (procedures, triggers, locking, isolation) is the heart of the course. When we change it, explain first and let me try it before you write it, unless I say otherwise. Write boilerplate, templates, config and tests with me freely.
- Check current library versions before adding a dependency, and pin what we install in `requirements.txt`.
- After each milestone, suggest one resume bullet ending in a number we actually measured, and one likely viva or interview question with a short answer.
- End each session with a short "Progress update" block I can paste into my progress log.

## Commands

Load or reset the database (as root). `source` works in every shell; PowerShell has no `<` redirection.

```
mysql -u root -p -e "source db/schema.sql"      # WIPES and recreates the ledgerguard database
mysql -u root -p -e "source db/seed.sql"        # demo data; every demo password is demo1234
mysql -u root -p -e "source db/app_user.sql"    # least-privilege app login (MySQL only); re-run after every schema reload
```

Tests (they use their own database, `ledgerguard_test`, and never touch `ledgerguard`):

```
pytest tests -q                   # needs LG_TEST_DB_PASSWORD (root) in the environment or .env; expect 428 passed
pytest tests/web -q               # the 302 web tests only; run one file while working on a page
```

Run the app: `uvicorn app.main:app --reload`, then open http://127.0.0.1:8000

## Rules that must never break

1. Money moves only through `CALL sp_transfer(...)`, and reversals only through an approved `REVERSE_TRANSFER` request. Python never writes `transfers`, `ledger_entries` or `accounts.balance`.
2. Never UPDATE or DELETE `transfers`, `ledger_entries` or `audit_log`, or change a decided approval request. Triggers refuse with errors 5010 and 5012; fix a wrong payment with a reversal request.
3. Sensitive changes need two people. Unfreezing, reversals, and rule, policy and role changes go through `sp_request_change`, then `sp_decide_change` by a different logged-in user. The maker and the checker always come from the session, never from a form, and nothing applies such a change directly.
4. Limits change only through `sp_set_limit`; freezing only through `sp_freeze_wallet` or a confirmed alert.
5. Every request runs `SET @app_user_id = <logged-in user id>` on its connection before writing; the audit triggers record it.
6. A customer's own `account_id` comes from the session, never from a form or URL.
7. Every SQL statement uses `%s` parameters. No f-strings or string concatenation with user input.
8. Money is `decimal.Decimal` everywhere. Never `float`.
9. Connections use `autocommit=True`. Never wrap a procedure call in an app transaction: the procedures manage their own.
10. After any change in `db/`, run the full test suite and re-run `app_user.sql`. If a table, trigger or procedure count changes, update `docs/PROPOSAL.md` and `README.md`.

## Conventions

- Layout, pages, error codes and the procedure-calling pattern are in `docs/SPEC.md` (sections 2 to 4). Map MySQL error numbers to messages in one place, `app/db.py`.
- OUT parameters: `CALL sp_transfer(%s, %s, %s, %s, %s, @transfer_id, @result)`, then `SELECT @transfer_id, @result`. Result sets: `execute("CALL …")`, `fetchall()`, then drain with `nextset()`. Don't use the connector's deprecated `callproc`/`stored_results`.
- The messages of errors 5006 and 5030 to 5049 are written for users (they name the limit, the fee or the amount left). Show them as they are, with "Rs" replaced by "₹".
- Money forms carry a hidden `request_key` (uuid4) generated on GET, and redirect with 303 to the receipt after POST. Don't disable the submit button in JavaScript: double-submit protection is the database's job, and the demo shows it.
- Server-rendered Jinja2 pages with one local CSS file, and no CDNs, so the demo works offline in the lab.
- Amounts display as ₹ with Indian grouping (₹1,00,000.00) through a Jinja filter `inr`.

## Gotchas

- Files with `DELIMITER` (everything in `db/`) must run through the `mysql` client or MySQL Workbench. Python drivers cannot execute them.
- `sp_evaluate_fraud_rules` runs inside a trigger, so it cannot COMMIT, return a result set or use PREPARE. Rule logic is static SQL; only thresholds live in `fraud_rules`.
- A payment that raises a HIGH alert is held: `sp_transfer` returns `'HELD'` and writes the transfer row but no ledger lines. `sp_review_alert` writes them when the last open alert on it is a false alarm; confirmed fraud means it never gets any. The status (COMPLETED, HELD, REJECTED) is derived in `v_transfer_details`, never stored, so `transfers` stays append-only.
- Held money is still in `accounts.balance` but reserved. Anything that lets money leave a wallet must use balance minus held (`sp_transfer`'s funds check, the reversal check in `sp_decide_change`, BALANCE_DRAIN); pages show it as "available" (`wallet_funds` in `app/db.py`). Only a completed payment makes a recipient "known" to the new-payee rule and the cooling clock.
- `sp_review_alert` runs READ COMMITTED, like `sp_transfer`: two analysts clearing one held payment's alerts take turns on the wallet locks, and the second must see the first's decision to release it. Without it, `tests/test_concurrency.py` leaves payments stuck on hold.
- `sp_transfer` and `sp_decide_change` run `SET TRANSACTION ISOLATION LEVEL READ COMMITTED`, which fails if a transaction is already open on the connection.
- Lock order, in every procedure: an approval request first, then wallets in ascending `account_id` (one `SELECT … FORCE INDEX (PRIMARY) … FOR UPDATE`), then alerts. Keep it in any new code, or deadlocks come back; `tests/test_concurrency.py` races them.
- Inside a procedure, `IF EXISTS (SELECT …)` and `SET x = (SELECT …)` run as locking reads in InnoDB. Use `SELECT … INTO` for a plain read.
- The pool (`pool_reset_session=True`) clears `@app_user_id` when a connection goes back, so set it at the start of every request.
- A DATETIME OUT parameter comes back as a string: read `sp_set_limit`'s with `SELECT CAST(@effective_from AS DATETIME(6))`.
- A pending limit raise takes effect by itself: `v_effective_limits` compares `pending_from` with `NOW(6)`, so no job has to run.
- The ledger does not store debit or credit: the sign of `amount` says it, and `sp_account_statement` returns a computed `entry_side`.
- MySQL keeps grants after `DROP DATABASE`, so `app_user.sql` drops and recreates the login and its role. Re-run it after every `schema.sql` reload.
- MariaDB (XAMPP) reports a failed CHECK as error 4025; MySQL uses 3819. Handle both. `db/app_user.sql` uses MySQL roles, so on XAMPP the app connects as root and 69 tests run (`--ignore=tests/test_privileges.py`).
- `seed.sql` backdates history with `SET TIMESTAMP`, which changes NOW() for that session only. It has two admins and two analysts, so every approval has a second person.
- The tests drop and recreate `ledgerguard_test` for every test. The mysql client must be on PATH (on Windows, add MySQL Server's `bin` folder).

## Definition of done

A change is done when all tests pass, no code writes money tables directly, every new page has a web test, and I can explain it.
