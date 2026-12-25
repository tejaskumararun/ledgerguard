# LedgerGuard implementation spec

LedgerGuard is a web-based digital wallet with a double-entry ledger, ACID transfers, real-time fraud rules, spending limits, maker-checker approvals and an append-only audit log. It is a DBMS course project that will later feed a machine-learning fraud project (placement plan P2).

**Status (30 October 2026):** everything below is built and tested on MySQL 8.0.46: the database layer in `db/` (109 tests in `tests/`), the web application (sections 4.1 to 4.6, 304 web tests in `tests/web/`, including the demonstration of section 7 as one end-to-end test) and the race demonstration (section 5, 17 tests). Milestone 5 added payments held for review (section 3.8). Before milestone 5, 69 of the then 87 database tests also passed on MariaDB 10.11 (all but the MySQL-only privilege tests); it has not been re-run since. The full proposal (ER model, mapping, normalization) is in `docs/PROPOSAL.md`.

---

## 1. Stack

Versions below were current on PyPI on 26 September 2026. Check again before installing anything new.

| Layer | Choice | Notes |
| --- | --- | --- |
| Language | Python 3.12 or newer | |
| Web framework | FastAPI 0.142, served by Uvicorn 0.54 | Server-rendered pages, no JavaScript framework |
| Templates | Jinja2 3.1 | One base layout; a small local CSS file (no CDN, the lab may be offline) |
| Forms and sessions | python-multipart, Starlette `SessionMiddleware` (needs itsdangerous) | Signed-cookie sessions |
| Database driver | mysql-connector-python 26.7, with `MySQLConnectionPool` | Raw SQL with `%s` parameters. No ORM, so the SQL stays visible for the viva |
| Passwords | pwdlib with Argon2 (`PasswordHash.recommended()`) | Verifies the Argon2id hashes in `db/seed.sql` |
| Config | python-dotenv, `.env` | Never commit `.env` |
| Tests | pytest 9, httpx2 (for FastAPI's `TestClient`) | |
| Database | MySQL Community Server 9.7 LTS or 8.4 LTS | XAMPP's MariaDB works too; see section 3.6 |

## 2. Target layout

```
ledgerguard/
  CLAUDE.md, README.md, USAGE.md, requirements.txt, pytest.ini, .env.example, .gitignore
  app/
    main.py            FastAPI app, middleware, routers, Jinja filters, error handlers
    config.py          settings read from the environment
    db.py              connection pool, query helpers, procedure calls, error mapping
    security.py        password hashing, session user, role guards, CSRF token
    formatting.py      amounts from forms (parse_amount), fee preview, the inr and when filters
    templating.py      the Jinja environment, render() and flash messages
    routers/
      auth.py          register, login, logout
      customer.py      dashboard, deposit, withdraw, send, receipts, payees, limits, freeze, statement
      analyst.py       alert queue and review, rules, freeze, ledger check, money trail (extended)
      approvals.py     change requests, the approvals queue and decisions (analysts and admins)
      admin.py         users and roles, policies, audit log
    templates/         base.html plus one template per page
    static/style.css
  db/                  DONE: schema.sql, seed.sql, app_user.sql, extended/money_trail.sql
  scripts/race_test.py DONE: the race demonstration (section 5)
  tests/               DONE: database tests and tests/web/ (section 6)
  docs/                SPEC.md (this file), PROPOSAL.md, diagrams
```

---

## 3. Database contract

### 3.1 What exists

| Kind | Objects |
| --- | --- |
| Tables (11) | `users`, `accounts`, `wallet_limits`, `payees`, `transfers`, `ledger_entries`, `fraud_rules`, `fraud_alerts`, `policies`, `approval_requests`, `audit_log` |
| Views (2) | `v_transfer_details`: each transfer with its derived `transfer_type` (DEPOSIT, PAYMENT, WITHDRAWAL, REVERSAL), its derived `status` (COMPLETED, HELD, REJECTED; section 3.8), fee, `reverses_transfer_id`, both account numbers and both owners' names (the system account shows as "External bank"). `v_effective_limits`: each wallet's per-transfer and daily limit in force now (`effective_amount`), any pending raise (`pending_amount`, `pending_from`) and whether it is the default (`is_default`) |
| Procedures (9) | `sp_transfer`, `sp_evaluate_fraud_rules` (trigger-only), `sp_set_limit`, `sp_freeze_wallet`, `sp_request_change`, `sp_decide_change`, `sp_review_alert`, `sp_account_statement`, `sp_verify_ledger` |
| Extended procedure | `sp_money_trail` in `db/extended/money_trail.sql` (written and tested, not loaded by default) |
| Triggers (16) | 1 balance upkeep, 1 fraud detection, 6 append-only guards, 2 approval guards, 6 audit |
| Reference data | the 5 fraud rules, the 8 policies, the SYSTEM account (`account_id` 1, `account_no` 1000000000) that stands in for the outside bank, and the FEES account (`account_id` 2, `account_no` 1000000001) that collects fees, inserted by `schema.sql` |
| Demo data | `seed.sql`: 2 admins, 2 analysts, 5 customers, 26 transfers over 20 days, 6 open alerts (one per rule, plus a second spike), 3 payments on hold, a pending limit raise, and 2 requests waiting for a second person. Every demo password is `demo1234` |

Demo logins, all at example.com: admins `admin@` (Meera) and `admin2@` (Arjun); analysts `analyst@` (Vikram) and `analyst2@` (Sneha); customers `aarav@`, `priya@`, `rohan@`, `ananya@`, `kabir@`. Two of each staff role, so there is always a second person to approve.

Ledger lines: every completed transfer has line 1, the DEBIT on the sender (`-(amount + fee)`), and line 2, the CREDIT to the receiver (`+amount`). A withdrawal with a fee adds line 3, a CREDIT of `+fee` to the FEES account. The side is not stored: a negative amount is a debit. A payment on hold has no lines yet (section 3.8).

### 3.2 Procedure signatures

```sql
CALL sp_transfer(p_idempotency_key, p_from_account_id, p_to_account_id, p_amount, p_note,
                 @transfer_id, @result);        -- @result is 'CREATED', 'HELD' or 'REPLAYED'
     -- a withdrawal (wallet to SYSTEM) also charges the fee set in policies
CALL sp_set_limit(p_account_id, p_actor_id, p_limit_type, p_amount, @effective_from);
     -- p_limit_type 'PER_TRANSFER' or 'DAILY'; lowering applies now, a raise at @effective_from
CALL sp_freeze_wallet(p_account_id, p_actor_id);      -- the owner, an analyst or an admin
CALL sp_request_change(p_actor_id, p_change_type, p_target_id, p_field_name, p_new_value,
                       p_reason, @approval_id);
CALL sp_decide_change(p_approval_id, p_checker_id, p_decision, p_note, @result_id);
     -- p_decision 'APPROVE' or 'REJECT'; @result_id is the reversal's transfer_id, else NULL
CALL sp_review_alert(p_alert_id, p_reviewer_id, p_decision, p_note);
     -- p_decision is 'CONFIRMED_FRAUD' or 'FALSE_ALARM'; confirming freezes the sender.
     -- On a payment on hold, confirming stops it; the last false alarm releases it
CALL sp_account_statement(p_account_id, p_from_date, p_to_date);
     -- one result set: transfer_id, created_at, transfer_type, entry_side (from the sign),
     -- counterparty_account_no, counterparty_name, note, fee, reverses_transfer_id,
     -- amount (signed; a withdrawal's includes its fee), running_balance
CALL sp_verify_ledger();
     -- one result set of 5 rows: check_name, measured, result ('PASS' or 'FAIL')
CALL sp_money_trail(p_account_id, p_since, p_max_hops);   -- extended
     -- hop, transfer_id, created_at, transfer_type, from/to account_no and name, amount
```

Deposits are `sp_transfer(key, SYSTEM, wallet, …)`; withdrawals are `sp_transfer(key, wallet, SYSTEM, …)`. Look the SYSTEM and FEES accounts up once at startup by `account_type` instead of hard-coding 1 and 2. Money leaving a wallet must fit its limits and the new-payee cap; deposits and reversals are never limited.

The five change types of `sp_request_change`. Analysts and admins can request any of them; nobody can decide their own request.

| `p_change_type` | `p_target_id` | `p_field_name` | `p_new_value` | Who approves |
| --- | --- | --- | --- | --- |
| `UNFREEZE_WALLET` | `account_id` of a frozen wallet | NULL | NULL | another analyst or admin |
| `REVERSE_TRANSFER` | `transfer_id` of a wallet-to-wallet payment | NULL | NULL | another analyst or admin |
| `UPDATE_RULE` | `rule_id` | `severity`, `amount_threshold`, `count_threshold`, `window_minutes`, `factor` or `is_active` | the value as text: `'HIGH'`, `'4'`, `'2500.00'`, `'0'` or `'1'` | another analyst or admin |
| `UPDATE_POLICY` | `policy_id` | ignored (set to `policy_value`) | a number with at most 2 decimals | another admin |
| `CHANGE_ROLE` | `user_id`, not your own | NULL | `'CUSTOMER'`, `'ANALYST'` or `'ADMIN'` | another admin |

A reversal is a new transfer from the receiver back to the sender with `reverses_transfer_id` set and idempotency key `reversal-<transfer_id>`. It pays no fee, ignores limits and frozen wallets, raises no alerts, and is refused if the receiver no longer holds the money. A payment can be reversed once.

### 3.3 Calling procedures from Python

This is the pattern the tests use (`tests/conftest.py`, class `Bank`). It avoids the connector's deprecated `callproc`/`stored_results` API.

```python
# OUT parameters: pass session variables, then read them back
cur = conn.cursor()
cur.execute("CALL sp_transfer(%s, %s, %s, %s, %s, @transfer_id, @result)",
            (key, from_id, to_id, amount, note))
cur.execute("SELECT @transfer_id, @result")
transfer_id, result = cur.fetchone()

# A DATETIME OUT parameter comes back as text: cast it in the SELECT
cur.execute("CALL sp_set_limit(%s, %s, %s, %s, @effective_from)",
            (account_id, user_id, "DAILY", amount))
cur.execute("SELECT CAST(@effective_from AS DATETIME(6))")

# Result sets: execute CALL, then walk the sets with nextset()
cur = conn.cursor(dictionary=True)
cur.execute("CALL sp_account_statement(%s, %s, %s)", (account_id, date_from, date_to))
rows = cur.fetchall()
while cur.nextset():
    pass
```

- Every procedure takes its locks in one order: an approval request first, then wallets in ascending `account_id` (one `SELECT … FORCE INDEX (PRIMARY) … FOR UPDATE`), then alerts. `sp_review_alert` locks the wallet before the alert for this reason. New database code must keep the order.
- Open connections with `autocommit=True`. The procedures that write start and commit their own transaction, and `SET TRANSACTION ISOLATION LEVEL` inside `sp_transfer` and `sp_decide_change` fails if a transaction is already open. Never wrap a procedure call in an application-level transaction.
- The one multi-statement write the app does itself is registration (insert `users`, then `accounts`). Use `conn.start_transaction()` … `conn.commit()`, with `rollback()` on error.
- Pool with `MySQLConnectionPool(pool_size=5, pool_reset_session=True, autocommit=True, …)`. Resetting the session on return clears `@app_user_id`, so it must be set again at the start of every request.

### 3.4 Who did it: `@app_user_id`

The six audit triggers record `@app_user_id` as the actor. A FastAPI dependency that hands out a connection must run `SET @app_user_id = %s` with the logged-in user's id (or `NULL` for anonymous pages) before any write. `sp_set_limit`, `sp_freeze_wallet`, `sp_decide_change` and `sp_review_alert` also set it to the acting user, so their audit rows are right even if the app forgets.

### 3.5 Error codes

Every custom error uses SQLSTATE `45000`. `mysql.connector.Error` exposes `.errno` and `.msg`. Map them in one place (`db.py`) to a user message and an HTTP status. The messages of 5006 and 5030 to 5049 are written for the user and can be shown as they are, after replacing "Rs" with "₹" (they name the limit, the fee or the amount left).

| errno | Raised by | Meaning | Show the user | HTTP |
| --- | --- | --- | --- | --- |
| 5000 | sp_transfer | Missing or short request key | "This form expired. Reload the page and try again." | 400 |
| 5001 | sp_transfer | Amount is zero or negative | "Enter an amount greater than zero." | 400 |
| 5002 | sp_transfer | Same account on both sides | "You can't send money to your own wallet." | 400 |
| 5003 | sp_transfer, sp_set_limit, sp_freeze_wallet | Account not found | "No wallet has that account number." | 404 |
| 5004 | sp_transfer | Sending wallet frozen | "Your wallet is frozen. Contact support." | 403 |
| 5005 | sp_transfer | Receiving wallet frozen | "That wallet can't receive money right now." | 409 |
| 5006 | sp_transfer | Insufficient funds (for a withdrawal, the amount plus the fee) | The procedure's message | 409 |
| 5007 | sp_transfer | Request key reused with different details | "This form was already used for a different payment. Start again." | 409 |
| 5008 | sp_transfer | A house account used directly, such as paying the FEES account | "That account can't be used." | 400 |
| 5010 | guard triggers | UPDATE or DELETE on append-only history | Never shown: a code bug. Log it | 500 |
| 5012 | guard triggers | Editing or deleting an approval request outside `sp_decide_change` | Never shown: a code bug. Log it | 500 |
| 5020 | sp_review_alert | Alert not found | "Alert not found." | 404 |
| 5021 | sp_review_alert | Already reviewed | "Someone already reviewed this alert." | 409 |
| 5022 | sp_review_alert | Reviewer is not an active analyst or admin | "You can't review alerts." | 403 |
| 5023 | sp_review_alert | Bad decision value | "Choose Confirm fraud or False alarm." | 400 |
| 5024 | sp_review_alert | A false alarm would release a payment on hold while the sender or receiver is frozen | The procedure's message | 409 |
| 5030 | sp_transfer | Above the per-transfer limit | The procedure's message | 409 |
| 5031 | sp_transfer | Over the daily limit (a rolling 24 hours) | The procedure's message | 409 |
| 5032 | sp_transfer | New-payee cap during the cooling period | The procedure's message | 409 |
| 5033 | sp_set_limit | Bad limit type, or a limit of zero or less | "Enter a limit greater than zero." | 400 |
| 5040 | sp_request_change, sp_decide_change | No reason, unknown change type or bad decision value | The procedure's message | 400 |
| 5041 | sp_set_limit, sp_freeze_wallet, sp_request_change, sp_decide_change | Not allowed: not the owner or staff, changing your own role, or approving a policy or role change without being an admin | The procedure's message | 403 |
| 5042 | sp_decide_change | Request not found | "Request not found." | 404 |
| 5043 | sp_decide_change | Already decided, usually by someone a moment earlier | "Someone already decided this request." | 409 |
| 5044 | sp_decide_change | Deciding your own request | "A different person must decide your request." | 403 |
| 5045 | sp_request_change, sp_decide_change | Reversal not allowed: not a wallet-to-wallet payment, never went through (on hold or rejected), already reversed, or already requested | The procedure's message | 409 |
| 5046 | sp_decide_change | The receiver no longer holds enough to reverse | The procedure's message | 409 |
| 5047 | sp_request_change | Target (wallet, transfer, rule, policy or user) not found | The procedure's message | 404 |
| 5048 | sp_request_change, sp_decide_change | Invalid new value, or a fee minimum above the maximum | The procedure's message, as a field error | 400 |
| 5049 | sp_request_change, sp_decide_change | The wallet is not frozen, or no longer frozen | The procedure's message | 409 |
| 3819 (MySQL), 4025 (MariaDB) | CHECK constraints | A value breaks a rule | Say which field, from the form's own validation | 400 |
| 1062 | UNIQUE keys | Duplicate: email or phone taken, payee already saved, nickname in use | Name the field | 409 |
| 1213, 1205 | InnoDB | Deadlock or lock-wait timeout (not seen in tests) | Retry once, then "Busy, try again" | 503 |
| 1142, 1143, 1370 | privileges | The code tried a direct write the app login may not do | Never shown: a code bug. Log it | 500 |

### 3.6 Two logins, and XAMPP

- **Admin work** (loading `schema.sql`, `seed.sql`, running the tests): `root`.
- **The running app**: `ledgerguard_app`, created by `db/app_user.sql`. It can read everything, and write only: user profile fields and `is_active` (not `role`), a new wallet's `account_no` and owner, and payees (not `added_at`, which the database stamps, so nobody can backdate a payee past the new-payee cap). Everything else goes through the 8 public procedures, the only ones it may execute (`sp_evaluate_fraud_rules` is trigger-only). Before running `app_user.sql`, replace `change-this-password` (2 places) and put the same value in `.env`. The script drops and recreates the login and its role, because MySQL keeps grants after a database is dropped: re-run it after every `schema.sql` reload.
- **XAMPP (MariaDB)**: `schema.sql`, `seed.sql`, the money trail and the database tests all run on MariaDB 10.11. `app_user.sql` uses MySQL roles, so on XAMPP connect the app as `root` for local development, accept errno 4025 as well as 3819 for CHECK failures, and run the tests without the privilege suite: `pytest tests -q --ignore=tests/test_privileges.py` (69 passed before milestone 5; not re-run since).

### 3.7 Rules the app must never break

1. Money moves only through `sp_transfer`, and reversals only through an approved `REVERSE_TRANSFER` request. Python never inserts or updates `transfers`, `ledger_entries` or `accounts.balance`.
2. Nothing updates or deletes `transfers`, `ledger_entries` or `audit_log`, and a decided approval request never changes (the triggers refuse anyway). Fix a wrong payment with a reversal request.
3. Limits change only through `sp_set_limit`. Freezing goes through `sp_freeze_wallet` or a confirmed alert. Unfreezing, reversals, and rule, policy and role changes go through `sp_request_change`, then `sp_decide_change` by a different person: the requester and the checker are always the logged-in user, never a form field.
4. Every request sets `@app_user_id` before writing.
5. A customer's own `account_id` always comes from the session, never from a form field or URL.
6. Every SQL statement uses `%s` parameters. No f-strings or concatenation with user input.
7. Money is `decimal.Decimal` from form to database and back. Never `float`.
8. Schema changes go in `db/` files, followed by a full test run and a re-run of `app_user.sql`. If a table, trigger or procedure count changes, update `docs/PROPOSAL.md` and the README.

### 3.8 Payments held for review (milestone 5)

A payment or withdrawal that raises a HIGH alert waits for an analyst instead of completing at once. Today the HIGH rules are NEW_PAYEE_LARGE, BALANCE_DRAIN and REPEATED_ALERTS (two different rules on one wallet within 60 minutes, counting the alert this payment just raised, not counting false alarms); an approved `UPDATE_RULE` on `severity` changes which rules hold.

- **Holding.** `sp_transfer` inserts the transfer row (its trigger runs the rules), sees a HIGH alert on it, commits with no ledger lines and returns `'HELD'`. No new account and no status column: the money stays in the sender's wallet.
- **Reserved, not spendable.** The available balance is the balance less the sender's payments on hold (amount plus fee). `sp_transfer`'s funds check, the reversal check in `sp_decide_change` and BALANCE_DRAIN all use it, and the dashboard and withdraw page show it.
- **Derived status.** `v_transfer_details.status` is COMPLETED (it has ledger lines), REJECTED (no lines, and fraud was confirmed on one of its alerts) or HELD (no lines yet). It is computed, like `transfer_type`, so `transfers` stays append-only.
- **Deciding.** In `sp_review_alert`, confirming fraud on any alert of a held payment stops it for good and freezes the sender. When a false alarm clears its last open alert, the procedure writes the ledger lines then, exactly as `sp_transfer` would have: the money moves at that moment. It refuses (5024) while the sender or receiver is frozen. It locks every account the release touches in ascending order, then the alert, and runs READ COMMITTED, so two analysts clearing one payment's alerts at once release it exactly once.
- **History-based checks.** Attempts count: held and rejected payments still count toward velocity, spike averages, the daily limit and the new-payee cap. But only a completed payment makes a recipient "known" to NEW_PAYEE_LARGE and starts the new-payee cooling clock.
- **Who sees what.** The sender sees "on hold" or "stopped" on the receipt; the receiver sees nothing until it completes (404 on the receipt), so a possible mule is not warned. A held payment cannot be reversed (5045): no money moved. `sp_verify_ledger` accepts a transfer with no lines only if a HIGH alert explains it, and a fifth check fails if any wallet's balance is below what its held payments reserve.

---

## 4. The web application

### 4.1 Configuration (`.env`)

`LG_DB_HOST`, `LG_DB_PORT`, `LG_DB_NAME`, `LG_DB_USER`, `LG_DB_PASSWORD` for the app login; `LG_SECRET_KEY` for signing session cookies; `LG_MAX_TRANSFER` (default 100000) as the largest single amount the forms accept. The tests read `LG_TEST_DB_*` instead (see `tests/conftest.py`).

### 4.2 Sessions, roles and CSRF

- Login stores `user_id` and `role` in the session. On every request, reload the user and reject if `is_active` is false. Reloading also picks up a role change the moment it is approved.
- Guards: `require_customer` (role CUSTOMER and has a wallet), `require_staff` (ANALYST or ADMIN), `require_admin`.
- After login, send customers to `/dashboard`, analysts to `/analyst/alerts`, admins to `/approvals`.
- CSRF: keep a random token in the session, put it in a hidden field in every POST form, and reject a POST whose token does not match (403).
- Session cookie: `same_site="lax"`, `https_only=False` for local HTTP.
- Error pages for 403, 404 and 500 that reuse the base layout.

### 4.3 Pages

| Route | Method | Who | What it does | Database |
| --- | --- | --- | --- | --- |
| `/register` | GET, POST | anyone | Create a customer and their wallet. Name, email, 10-digit phone, password (at least 8 characters, typed twice) | One transaction: `INSERT users`, then `INSERT accounts` with a random 10-digit `account_no` starting 2 to 9; retry up to 5 times on duplicate 1062 |
| `/login` | GET, POST | anyone | Email and password | `SELECT … FROM users WHERE email = %s`, then verify the hash |
| `/logout` | POST | logged in | Clear the session | |
| `/dashboard` | GET | customer | Available balance (balance less payments on hold) and the payments on hold, a frozen banner if frozen, both limits in force and any pending raise with when it applies, last 10 entries, links | `accounts`, `v_effective_limits`, `v_transfer_details` |
| `/deposit` | GET, POST | customer | Add money "from your bank" | `sp_transfer(key, SYSTEM, wallet, …)` |
| `/withdraw` | GET, POST | customer | Send money "to your bank". Show the fee and the total before the customer confirms | fee policies from `policies`, then `sp_transfer(key, wallet, SYSTEM, …)` |
| `/send` | GET, POST | customer | Pay a wallet chosen by account number or saved payee; optional note (140 characters). Limit and new-payee errors show the procedure's message | Look up the receiver by `account_no` (must be a WALLET that is not yours), then `sp_transfer` |
| `/transfers/{id}` | GET | customer | Receipt with the fee and, if not completed, "on hold" or "stopped". A reversal links to the payment it undoes, and a reversed payment links to its reversal. 404 unless the customer sent it, or received it and it completed | `v_transfer_details` |
| `/payees` | GET, POST | customer | List; add by account number and nickname. Say that a new payee can receive at most ₹5,000 in its first 24 hours | `payees`, `policies` |
| `/payees/{account_id}/delete` | POST | customer | Remove a saved payee | `DELETE FROM payees` |
| `/limits` | GET, POST | customer | Both limits in force, any pending raise, and a form to change either. After a raise, say when it applies | `v_effective_limits`, `sp_set_limit` |
| `/freeze` | POST | customer | Freeze my own wallet ("I lost my phone"), after a confirmation page. Unfreezing needs staff | `sp_freeze_wallet` |
| `/statement` | GET | customer | Date range (default: last 30 days), with fees and reversals marked; `?format=csv` downloads it | `sp_account_statement` |
| `/analyst/alerts` | GET | staff | Queue: OPEN first, then HIGH before MEDIUM before LOW, oldest first. Filter by status and rule | `fraud_alerts` joined to `fraud_rules` and `v_transfer_details` |
| `/analyst/alerts/{id}` | GET | staff | The alert, its transfer, the sender's last 10 transfers, other alerts on the same wallet; buttons to review, freeze, or request a reversal | same, plus `transfers` |
| `/analyst/alerts/{id}/review` | POST | staff | Confirm fraud or mark a false alarm, with a note. The page says what the decision does to a payment on hold (stop it, release it, or wait for its other alerts) | `sp_review_alert` |
| `/analyst/accounts/{id}` | GET | staff | A wallet: owner, status, balance, limits, recent transfers; buttons to freeze or to request an unfreeze | `accounts`, `v_effective_limits`, `v_transfer_details` |
| `/analyst/accounts/{id}/freeze` | POST | staff | Freeze a wallet at once | `sp_freeze_wallet` |
| `/analyst/rules` | GET, POST | staff | Each rule with its thresholds. A change becomes an `UPDATE_RULE` request, one field per request, with a reason | `fraud_rules`, `sp_request_change` |
| `/requests` | POST | staff | File an unfreeze or reversal request from the wallet, alert or receipt page, with a reason | `sp_request_change` |
| `/approvals` | GET | staff | Pending requests, oldest first: what, target, new value, reason, who asked and when. No Approve button on your own requests, or on policy and role changes for analysts | `approval_requests` joined to `users` |
| `/approvals/{id}` | POST | staff | Approve or reject with a note. On an approved reversal, link to the new transfer | `sp_decide_change` |
| `/approvals/history` | GET | staff | Decided requests, newest first, with maker, checker and note | `approval_requests` |
| `/analyst/ledger-check` | GET | staff | Run the health check and show PASS or FAIL per row | `sp_verify_ledger` |
| `/admin/users` | GET, POST | admin | List users with role, active flag and wallet status. Creating a staff login inserts the user (role CUSTOMER, no wallet), then files a `CHANGE_ROLE` request for a second admin | `users`, `accounts`, `sp_request_change` |
| `/admin/users/{id}/role` | POST | admin | Request a role change; another admin approves it | `sp_request_change` |
| `/admin/users/{id}/active` | POST | admin | Enable or disable a login | `UPDATE users SET is_active` |
| `/admin/policies` | GET, POST | admin | The 8 policies with units. A change becomes an `UPDATE_POLICY` request for another admin | `policies`, `sp_request_change` |
| `/admin/audit` | GET | admin | Newest first, 50 per page, filter by table and record; show the actor's name | `audit_log` left-joined to `users` |
| `/analyst/trail/{account_id}` | GET | staff | Extended: the money trail, with `since` and `hops` inputs | `sp_money_trail` |

### 4.4 Money in forms

- Parse amounts with `Decimal`. Reject anything that is not a number, is zero or negative, has more than 2 decimal places, or is above `LG_MAX_TRANSFER`.
- Show a withdrawal's fee before confirming: `min(max, max(min, amount × percent / 100))` from the three fee policies, rounded half up to 2 places with `Decimal.quantize`. This is only a preview; the procedure charges the fee, and the receipt shows it.
- Show amounts as ₹ with Indian digit grouping, for example ₹1,00,000.00, through a Jinja filter named `inr`. Show debits in red with a minus sign and credits in green.
- Timestamps come from the MySQL server clock. Keep the app and MySQL on the same machine and display them as stored.

### 4.5 Request keys (idempotency)

- Every GET of `/deposit`, `/withdraw` or `/send` generates `uuid.uuid4().hex` and puts it in a hidden field `request_key`.
- The POST passes it to `sp_transfer`. On `CREATED`, `HELD` or `REPLAYED`, redirect (303) to `/transfers/{id}`, so a refresh cannot resubmit. `HELD` adds a flash saying the payment is on hold.
- Do not disable the Send button with JavaScript. Stopping double payments is the database's job, and the demonstration double-clicks on purpose.
- An approval needs no key: a second click on Approve gets 5043, which the page shows as "already decided".

### 4.6 Look and feel

Plain, clean HTML: a top bar with the product name, the user's name and role, and Log out; a narrow content column; tables for lists; one-line flash messages for success and errors; labels on every input. Staff pages show a count of pending approvals in the top bar. No external fonts, scripts or CSS, so the demo works offline.

---

## 5. The race demonstration (`scripts/race_test.py`)

The headline demo: the same workload run two ways.

1. **Naive version.** In a scratch database `ledgerguard_race` (never in `ledgerguard`), create `naive_wallets(id INT PRIMARY KEY, balance DECIMAL(14,2))` with 10 wallets of ₹1,000. Each transfer does what a typical student bank project does: `SELECT` both balances, check funds in Python, then two `UPDATE … SET balance = <value computed in Python>` statements, with autocommit on and no locking.
2. **LedgerGuard version.** In `ledgerguard_test`, freshly loaded with `schema.sql`, create 10 wallets with ₹1,000 each through deposits, then run the same transfers through `sp_transfer`. The payees are new, so raise `NEW_PAYEE_COOLING_CAP` above the largest possible per-pair total (as root, in this scratch copy) or keep amounts small enough that the cap never binds.
3. **Workload.** 20 threads × 25 transfers with a fixed random seed: random pairs, ₹1 to ₹400. Each thread uses its own connection.
4. **Report** for each version: transfers accepted and refused (5006 and any 5030 to 5032 count as refused), total money before and after, rupees created or lost, negative balances, deadlocks. For LedgerGuard, also `sp_verify_ledger`. Print a table, and save a bar chart to `docs/race-result.png` (matplotlib) for the report.
5. `--think-ms N` adds an N-millisecond pause between the read and the write in the naive version, to mimic a real app's processing time. Report results both with and without it, and say which is which.

Done when the naive version shows a non-zero difference and LedgerGuard shows zero, on the student's laptop.

---

## 6. Testing

### 6.1 Existing suites (all passing)

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_database.py` | 30 | Schema object counts, balances and books, validation errors, idempotent retries, frozen wallets, append-only guards, CHECK constraints, tamper detection, each fraud rule firing and not firing, threshold changes and their audit rows, alert review and its errors, statement running balance |
| `tests/test_features.py` | 33 | Fees (rate, floor, cap, the third ledger line, funds for amount plus fee); limits (default, rolling 24 hours, lowering at once, raising after 24 hours, a lower request cancelling a pending raise, owner only, audited); the new-payee cap; reversals (both wallets restored, no alerts or limits, frozen wallets, receiver spent the money, payments only, once only); maker-checker (customers refused, reasons required, self-approval blocked even by a direct UPDATE, decided requests frozen, rejection changes nothing, rule, policy and role changes, admin-only approvals, freeze and unfreeze); two checkers racing, one wins |
| `tests/test_concurrency.py` | 5 | 500 mixed payments, withdrawals and deposits from 20 threads: zero deadlocks, totals exact, fees collected equal fees charged, no negative wallet; 8 simultaneous retries of one request pay once; alert reviews (with freezes, unfreezes and releases of held payments) and reversals racing payments on the same wallets: zero deadlocks, books exact; three analysts clearing one held payment's three alerts at once release it exactly once; a release racing the sender's own payments never spends held money |
| `tests/test_holds.py` | 19 | Payments on hold: a HIGH alert holds, a MEDIUM one does not; held money is reserved; replays; release, rejection, several alerts, frozen wallets (5024), no reversal of a held payment, the receiver's held money in a reversal; BALANCE_DRAIN on the available balance; a rejected payment does not make the payee known; REPEATED_ALERTS (fires, false alarms and old alerts don't count); the two ledger checks |
| `tests/test_privileges.py` | 18 | The app login moves money, saves payees, sets limits and freezes and unfreezes through the procedures, but cannot write balances, transfers, ledger rows, alerts, rules, policies, limits, roles or approvals directly, backdate a payee, or delete history (MySQL only) |
| `tests/test_extended.py` | 4 | Money trail through a go-between wallet; hop limit; reversals and payments on hold left out |

Run them with a user that can create databases (they drop and recreate `ledgerguard_test` for every test; `ledgerguard` is never touched):

```
# macOS / Linux
LG_TEST_DB_PASSWORD=yourRootPassword pytest tests -q
# Windows PowerShell
$env:LG_TEST_DB_PASSWORD="yourRootPassword"; pytest tests -q
```

### 6.2 Web tests to add (`tests/web/`)

Use FastAPI's `TestClient` with the app pointed at `ledgerguard_test`, loaded with `schema.sql` and `seed.sql` by a fixture. Cover at least:

- login for each role, wrong password, disabled user
- role guards: a customer gets 403 on `/analyst/*`, `/approvals` and `/admin/*`; an analyst gets 403 on `/admin/*`
- registration creates a wallet; duplicate email or phone shows a field error
- deposit, withdraw and send succeed, and balances change; the withdrawal page shows the fee before confirming, and the receipt shows it
- two POSTs with the same `request_key` create one transfer and both land on the same receipt
- each `sp_transfer` error code shows its message (insufficient funds, frozen, unknown account, per-transfer limit, daily limit, new-payee cap)
- a limit raise shows when it applies, and the dashboard shows it as pending
- a customer cannot open another customer's receipt (404)
- the analyst confirms an alert and the sender's wallet becomes FROZEN, with audit rows naming the analyst
- an unfreeze request cannot be approved by its maker (no button, and a forged POST shows the 5044 message); a second analyst's approval unfreezes the wallet
- an approved reversal creates the new transfer, and the two receipts link to each other
- an analyst cannot approve a policy or role change; an admin can
- a rule change request with an invalid value shows a field error and creates no request
- a POST without the CSRF token gets 403

Keep every test green before each commit.

---

## 7. Demonstration script (about 8 minutes)

Reload the database first: `schema.sql`, then `seed.sql`, then `app_user.sql`. For step 10, also load `db/extended/money_trail.sql` and run the GRANT line from its header, after `app_user.sql`, because that script rebuilds the role.

1. Log in as `priya@example.com`: the dashboard with her limits, then the statement with its running balance and the ₹1 fee on her ₹1,000 ATM withdrawal.
2. Send ₹100 to Rohan and double-click Send: one transfer, one receipt.
3. Spending controls. As `rohan@`, send ₹2,500 to Priya: "Above your per-transfer limit of ₹2,000.00", a limit he set himself. As `kabir@`, send ₹6,000 to Rohan (6194827305), whom he has never paid: the ₹5,000 new-payee cap refuses it. As `ananya@`, the dashboard shows her daily-limit raise to ₹1,00,000 still pending, and her ₹12,000 to Kabir on hold: ₹34,900 of her ₹46,900 is available.
4. Log in as `analyst@` (Vikram): six open alerts, one per rule plus Rohan's spike, each with its reason; four are on payments marked "on hold". Confirm fraud on Aarav's balance-drain alert: his ₹18,500 withdrawal is stopped (his ₹19,900 stays) and his wallet freezes. Mark Ananya's new-payee alert a false alarm: her ₹12,000 is released to Kabir. As `aarav@`, the receipt says "Stopped", and paying fails: "Your wallet is frozen."
5. As Vikram, request an unfreeze of Aarav's wallet. The approvals queue shows it without an Approve button for him (a forged POST gets "A different person must decide your request"). Log in as `analyst2@` (Sneha) and approve it: the wallet is active again.
6. As Sneha, approve Vikram's waiting reversal of Rohan's duplicate ₹300 dinner payment: the reversal appears on Rohan's and Aarav's statements, and the two receipts link to each other. Approve his velocity-rule change (5 transfers to 4) too.
7. As `admin@`, open the audit log: the freeze, the alert review, the unfreeze and the rule change, each with who did it and when.
8. Run `python scripts/race_test.py`: the naive version loses money; LedgerGuard doesn't.
9. Run the ledger check: every row passes. In MySQL Workbench run `UPDATE accounts SET balance = balance + 500 WHERE account_id = 4;` (Priya's wallet) and run the check again: the cached-balance row fails.
10. Extended: the money trail from Priya shows her ₹9,000 went to Kabir, who cashed out ₹6,000.

---

## 8. Extended features (after the core works)

Each should end in one measured number for the report.

1. **Money-trail page.** The procedure is written and tested (`db/extended/money_trail.sql`); load it and grant EXECUTE on it to `ledgerguard_app_role`, again after every reload of `schema.sql` and `app_user.sql`. Add the page from section 4.3, linked from the alert detail page.
2. **Rule accuracy on PaySim.** PaySim is a synthetic mobile-money dataset with fraud labels, on Kaggle (the student downloads it; about 6.4 million rows). Take a slice, for example the first 72 hourly steps, and map `nameOrig`/`nameDest` to wallets, `CASH_IN` to deposits, `CASH_OUT` and `DEBIT` to withdrawals, and `PAYMENT` and `TRANSFER` to payments. In a scratch database, as root, first set the limit policies and the new-payee cap above PaySim's largest amount and the three fee policies to 0, or the preventive controls will refuse most of the replay. Replay in time order through `sp_transfer`, setting `SET TIMESTAMP` from `step` (1 step = 1 hour), and top up a wallet by deposit when PaySim's recorded balance would not cover a transfer. Then report per rule and overall: fraud caught (recall), share of alerts that were fraud (precision) and the false-alarm rate. Second number: replay again with the default policies and count the fraudulent and the genuine transfers the limits and the cap refuse. PaySim fraud is easy to spot, so present both as a baseline, not a claim about real fraud.
3. **Index timings.** Build about 1 million transfers with a multi-threaded loop over `sp_transfer`, in a scratch database with the limit, cooling and fee policies relaxed as above. Time the statement query and the alert queue with `EXPLAIN ANALYZE`, once normally and once with `IGNORE INDEX`, and report both in milliseconds.
4. **Hash-chained audit log.** Add `prev_hash` and `row_hash` (`CHAR(64)`) to `audit_log`, and a one-row table `audit_chain_head(id, last_hash)`. A BEFORE INSERT trigger on `audit_log` sets `NEW.created_at = CURRENT_TIMESTAMP(6)` explicitly, locks the head row (`SELECT … FOR UPDATE`), sets `NEW.prev_hash`, computes `NEW.row_hash = SHA2(CONCAT_WS('|', prev_hash, table_name, record_id, column_name, old_value, new_value, actor_user_id, created_at), 256)` and updates the head. Wrap the nullable columns in `COALESCE(…, '<null>')` so NULL and an empty string hash differently. Locking the head row serializes writers, so the chain cannot fork. `sp_verify_audit_chain()` walks rows in `audit_id` order and returns the first row whose hash does not match. Demo: as root, drop the guard trigger, edit one audit row, and the procedure names that row. This adds a 12th table and a 17th trigger; update the proposal's counts.
5. **Deadlock demonstration.** Write `sp_transfer_unordered`, a copy of `sp_transfer` that locks the sender first and then the receiver, instead of all accounts in one ascending-id read. Run opposite transfers (A to B and B to A) from many threads and count error 1213; show the latest deadlock with `SHOW ENGINE INNODB STATUS`. Then run the same workload through `sp_transfer`: zero.

## 9. After the course: placement plan P2

The wallet becomes the transaction source for the real-time fraud model.

- **Outbox.** `sp_transfer` also writes a row to a new `transfer_events` table in the same transaction. Debezium reads it and publishes to Kafka, so no event is lost and none is sent for a rolled-back transfer.
- **Shadow mode.** A LightGBM model scores every transfer without acting on it, compared against the rules on the same stream.
- **Three-way decisions.** Allow, ask for extra verification, or block, with cut-offs set by what a missed fraud costs versus an annoyed customer. The limits and the new-payee cap are already the first blocking layer.
- **Reasons and labels.** SHAP reasons on the alert page; analyst decisions and approved reversals become training labels; replay in time order to show drift and recovery after retraining.
- **Counters on P1.** Velocity features ("transfers in the last 10 minutes") live in the P1 Redis-compatible store, with real Redis as a fallback.

---

## 10. Viva and interview questions

| Question | Short answer |
| --- | --- |
| Why DECIMAL and not FLOAT for money? | FLOAT is binary floating point, so 0.1 + 0.2 is not exactly 0.3. DECIMAL stores exact base-10 values. |
| What is double-entry, and what does it buy you? | Every transfer writes a debit and one or two credits that cancel out, so the whole ledger always sums to zero. Any bug that creates or loses money breaks that sum, and `sp_verify_ledger` catches it. |
| Why is the fee a third ledger line? | Every rupee must land in some account. The sender's line carries amount plus fee, the receiver gets the amount, and the FEES account gets the fee, so the transfer still sums to zero and fee income is a provable balance. |
| Why is LEDGER_ENTRY a weak entity? | An entry has no identity of its own; it is "line 2 of transfer 42". Its key is the owner's key plus the partial key `line_no`. |
| Why isn't the debit or credit side stored? | The sign of the amount already says it. A stored side would depend on `amount`, a non-key attribute, which breaks BCNF. The statement computes it. |
| Balance is derived. Why store it? | So reading a balance is one row, not a sum over all history. Only a trigger writes it, a CHECK stops negatives, the app login cannot touch it, and `sp_verify_ledger` compares it with the ledger. |
| Two payments hit one wallet at the same moment. What happens? | `sp_transfer` locks the account rows with `SELECT … FOR UPDATE`, so the second waits, then sees the new balance. The concurrency test runs 500 at once with totals exact. |
| Why lock in ascending account id order? | A deadlock needs a cycle: A waits for B while B waits for A. `sp_transfer` locks every account involved, fees account included, in one locking read over the primary key, so every transaction locks in the same order and no cycle can form. `FORCE INDEX (PRIMARY)` matters: on a small table the optimizer preferred the `user_id` index, which would lock in a different order. |
| Did you ever hit a deadlock? | Yes, in stress runs: `sp_review_alert` locked the alert before the wallet, while a transfer's fraud rules read that wallet's alerts after locking the wallet. Opposite orders, so a cycle. The fix is one global lock order (approval request, wallets, alerts), and a test now races reviews, reversals and unfreezes against payments. |
| Why `SELECT COUNT(*) INTO` instead of `IF EXISTS (SELECT …)` inside procedures? | InnoDB runs a subquery in an `IF` or `SET` inside a procedure as a locking read. Those shared locks deadlocked `sp_request_change` with `sp_decide_change`; `SELECT … INTO` is a plain read. |
| Why READ COMMITTED inside `sp_transfer`? | Under REPEATABLE READ, plain reads use a snapshot that can be older than the rows just locked, so the limits and fraud rules could see a stale balance or miss a transfer that committed a moment ago. READ COMMITTED gives each read the latest committed data, and the row locks already provide the ordering. |
| What if the server crashes between the transfer row and the ledger rows? | They are in one transaction, so InnoDB's recovery rolls back the incomplete one: all or nothing. |
| How does a retried payment not pay twice? | Each form carries a unique request key with a UNIQUE constraint. A repeat returns the original transfer. Two simultaneous repeats queue on the same account lock, and the second finds the first. |
| Why does raising a limit wait 24 hours when lowering doesn't? | Lowering only reduces risk. Raising the limit is the first thing a thief who took over a wallet would do, so the delay gives the owner time to notice and freeze the wallet. |
| Limits or fraud rules: what is the difference? | Limits and the new-payee cap are preventive: they refuse a transfer before any money moves. Rules are detective: they flag a completed transfer for an analyst. Banks use both. |
| How is a wrong payment undone without editing history? | With a reversal: a new transfer in the opposite direction whose `reverses_transfer_id` points at the original. A UNIQUE key allows one reversal per payment, and the original row never changes. |
| Why does that foreign key sit on the reversal? | The original is recorded first and is append-only, so it can never be updated to point at a later reversal. |
| What stops an analyst approving their own request? | Three layers: `sp_decide_change` refuses (5044), the CHECK `chk_approvals_four_eyes` (`decided_by <> requested_by`) refuses even a direct UPDATE, and the app login cannot write `approval_requests` at all. |
| Could a hacked web app approve its own change? | It could pass two different user ids, because the database trusts the ids the app sends; the app takes them from the login session. Closing that gap needs per-user database logins or signed requests, which is out of scope. What an attacker still cannot do is write money, history or approval rows directly. |
| Two checkers approve the same request at once? | `sp_decide_change` locks the request row with `SELECT … FOR UPDATE`. The second waits, then finds it already decided and gets 5043. A test runs exactly this race. |
| Why isn't `approval_requests.target_id` a foreign key? | It names an account, a transfer, a rule, a policy or a user depending on `change_type`, and a foreign key can reference only one table. `sp_request_change` checks that the target exists. |
| Where does `wallet_limits` come from in the ER model? | `limits` is a multivalued, composite attribute of ACCOUNT. Mapping step 6 gives it its own relation, keyed by the owner's key plus `limit_type`. |
| Why keep limits, fees and the cooling period in a `policies` table? | Business rules become data: changing one is an approved, audited row update, not a code change and a redeploy. |
| Why can't the fraud procedure use COMMIT or dynamic SQL? | It runs inside a trigger. MySQL forbids ending the triggering statement's transaction there, and forbids prepared statements, so each rule is static SQL and only the thresholds live in a table. |
| Trigger versus stored procedure? | A procedure runs when called. A trigger runs automatically on INSERT, UPDATE or DELETE of its table and cannot be skipped by the caller. |
| Why is `transfer_type` not stored? | It is determined by the two account types and whether the transfer reverses another, a transitive dependency that would break 3NF. The view computes it. |
| Is the schema in BCNF? | Yes: in every relation, every determinant is a candidate key (the table in proposal section 6.4). |
| Why one audit row per changed column instead of JSON? | Atomic values keep first normal form, and the audit page can filter by column. |
| Can an admin still tamper with history? | The app login cannot. The database's root user can drop the guard triggers, which is why the extended hash chain exists: it detects any edit. |
| How are passwords stored? | Argon2id hashes with a per-user salt, never the password. |

## 11. Resume bullets (fill in the numbers after measuring)

- Built LedgerGuard, a double-entry digital wallet on MySQL (11 tables, 16 triggers, 9 stored procedures) with ACID, idempotent, multi-leg transfers: 0 balance mismatches and 0 deadlocks across N simultaneous transfers, where a naive design lost ₹X.
- Implemented 4 real-time fraud rules as database triggers plus preventive controls (per-transfer and daily limits with a 24-hour raise delay, a new-payee cap); on the PaySim dataset the rules caught X% of fraud at Y% false alarms, and the controls would have refused Z% of fraudulent transfers.
- Enforced maker-checker approval inside the database for unfreezes, payment reversals, and rule, policy and role changes, with an append-only audit trail; covered by N automated tests, including concurrent approval races.
- Cut statement-query time from X ms to Y ms on 1 million transfers with composite indexes, verified with EXPLAIN ANALYZE.
