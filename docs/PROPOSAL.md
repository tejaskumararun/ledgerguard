# DBMS Project Proposal: LedgerGuard

Copy of the proposal doc, exported 27 September 2026, for Claude Code's context. Submit the doc itself (download it as Word or PDF), not this file.

## 1. Title

**LedgerGuard: A Double-Entry Digital Wallet with Real-Time Rule-Based Fraud Detection**

LedgerGuard is a web-based digital wallet where every rupee moves through a MySQL stored procedure that is atomic and safe under concurrent use. Triggers check each transfer against fraud rules the moment it is recorded. Customers add money, pay other wallets, set their own spending limits and view statements; fraud analysts review alerts; sensitive changes, such as unfreezing a wallet or reversing a payment, need a second person's approval; and every change lands in an append-only audit log.

| Item | Detail |
| --- | --- |
| Domain | Finance (digital payments) |
| Application type | Web-based, runs stand-alone on a laptop |
| Frontend | HTML pages (Jinja2 templates) served by the backend |
| Backend | Python 3.12 or newer with FastAPI |
| Database | MySQL 9.7 LTS (8.4 LTS also works) |
| Tables | 11 |
| Triggers | 16, in 5 groups (at least 1 required) |
| Stored procedures | 9 core, plus 2 in the extended scope (at least 1 required) |

## 2. Survey of Existing System

Small payment setups today overwrite balances in place, find fraud after the money is gone, let one staff member change anything, and cannot prove their books are right. This covers campus and canteen wallets, cooperative credit societies and shop credit ledgers. It also covers the typical "bank management system" built as a student project, which follows the same design.

These systems work in one of three ways:

- **Manual or spreadsheet ledgers.** Staff keep balances in a register or an Excel sheet and edit them by hand.
- **Basic database applications.** One `accounts` table holds a balance column. Deposit, withdraw and transfer are separate UPDATE statements sent by the application, usually without a database transaction.
- **After-the-fact fraud review.** Suspicious activity surfaces in end-of-day reports or customer complaints.

**Disadvantages of the present system**

| Weakness | What goes wrong |
| --- | --- |
| Transfers are not atomic | Debit and credit are two separate updates. A crash between them loses money or creates it. |
| Race conditions (lost updates) | Two ₹800 payments sent at the same moment from a ₹1,000 wallet both succeed. The wallet ends at ₹200 although ₹1,600 left it. |
| Duplicate payments on retry | A double click or network retry pays twice, because nothing identifies a payment request. |
| The balance is the only record | Balances are overwritten, so no one can rebuild or verify how a balance was reached, or where a fee went. |
| Fraud is found late | Reviews happen at day end, after the money has moved. Rules are hard-coded, so changing a threshold needs a developer. |
| No spending controls | Customers cannot cap what leaves their wallet, and a newly added recipient can receive the whole balance at once. This is how account-takeover fraud empties a wallet in minutes. |
| History can be edited | Anyone with database access can change or delete records, and nothing logs who changed limits, freezes or roles. |
| Mistakes are fixed by editing | A duplicate or wrong payment is corrected by changing or deleting rows. The record of what happened is lost, and a correction looks the same as tampering. |
| One person can make any change | A single staff login can unfreeze an account, reverse a payment, or change a fraud threshold or a user's role, with no second check. One mistake or one dishonest employee is enough. |
| Poor data design | Spreadsheets repeat customer details in every transaction row. Changing one phone number means editing many rows (an update anomaly). |

## 3. Proposed System

LedgerGuard keeps the everyday features of a wallet but changes how money moves and how fraud is caught. Each change below fixes one weakness from Section 2 and is enforced inside the database, so a bug in the application cannot skip it. The one thing the database takes on trust is which logged-in user the application says is acting.

**Actual changes in the project**

| Change | How it works | Fixes |
| --- | --- | --- |
| Double-entry ledger | Every transfer writes balanced ledger lines: minus for the sender, plus for the receiver. Each transfer's lines, and so all rows in the system, always sum to zero. The balance column is a cache kept in step by a trigger. | The balance is the only record |
| Fees as a third ledger line | A withdrawal's fee (0.5%, at least ₹5 and at most ₹25) is a third ledger line that credits a fees account. The transfer still sums to zero, and fee income can be proven from the ledger like any other balance. | The balance is the only record |
| One ACID transfer procedure | `sp_transfer` locks every account involved in a fixed order (lowest account ID first), checks status, limits and funds, writes the transfer and its ledger lines, then commits. Any failure rolls back everything. | Non-atomic transfers, race conditions, deadlocks |
| Idempotency keys | Every payment request carries a unique key with a UNIQUE constraint. A retried request returns the original transfer instead of paying again. | Duplicate payments |
| Spending limits and new-payee cooling | `sp_transfer` enforces each wallet's per-transfer and daily limits. Lowering a limit applies at once; raising one waits 24 hours, so someone who takes over a wallet cannot raise the limit and empty it. For 24 hours after a recipient is saved or first paid, at most ₹5,000 can go to them. | No spending controls |
| Real-time fraud rules | A trigger checks each new transfer against rules stored in a `fraud_rules` table and raises alerts in the same transaction. Analysts change thresholds from a screen, with a second analyst's approval. | Late fraud detection, hard-coded rules |
| Reversals as linked transfers | A duplicate or wrong payment is undone by a new transfer in the opposite direction that points to the original. A UNIQUE key allows at most one reversal per payment, and the original is never edited. | Mistakes fixed by editing |
| Maker-checker approvals | Unfreezing a wallet, reversing a payment, and changing a fraud rule, a policy or a user's role need two people: one requests, a different one approves, and only then does the database apply the change. A CHECK constraint blocks self-approval even outside the procedures. | One person can make any change |
| Append-only records and audit log | Triggers reject any UPDATE or DELETE on transfers, ledger rows and the audit log, and any change to an approval request other than deciding it. Changes to rules, policies, limits, alert decisions, account status and user roles are logged with old values, new values and who made them. | Editable history |
| Least-privilege app login | The web app connects with a database login that can read data but cannot write balances, transfers, ledger rows, alerts, limits, rules, policies, roles or approvals directly. Everything goes through the procedures, so even an SQL-injection bug could not change a balance without a ledger entry, rewrite history or skip a check. The procedures do trust the user ids the app passes, which come from the login session. | Editable history |
| Normalized schema | Relations are in BCNF (Section 6). The deliberate copies (the cached balance, the ledger's copy of each transfer and its fee, and a reversal's copy of its payment) are checked by a procedure. | Update anomalies |

**Modules**

| User | Screens |
| --- | --- |
| Customer | Register and log in; dashboard with balance and limits; add money; withdraw to bank, with the fee shown before confirming; send money to an account number or saved payee; manage payees; set spending limits; freeze own wallet; statement with running balance, fees and reversals |
| Fraud analyst | Alert queue; review an alert (confirming fraud freezes the sender's wallet automatically); freeze a wallet; request an unfreeze, a payment reversal or a rule change; approvals queue for other people's requests; ledger health check |
| Admin | Everything an analyst can do; users and roles; policy settings; approving role and policy changes, which only an admin can do; audit log viewer |

Money is simulated. "Add money" moves funds from a system account that stands in for the outside bank, and fees collect in a second house account, so every rupee in the system has a matching ledger entry.

**Triggers (16 in 5 groups)**

| Group | Trigger | Fires on | Purpose |
| --- | --- | --- | --- |
| Balance upkeep | `trg_ledger_entries_after_insert` | AFTER INSERT on `ledger_entries` | Adds the entry's amount to the account's cached balance |
| Fraud detection | `trg_transfers_after_insert` | AFTER INSERT on `transfers` | Calls `sp_evaluate_fraud_rules`, which writes alerts; reversals are skipped |
| Append-only guards (6) | `trg_<table>_before_update`, `trg_<table>_before_delete` | BEFORE UPDATE and BEFORE DELETE on `transfers`, `ledger_entries`, `audit_log` | Reject the change with an error |
| Approval guards (2) | `trg_approval_requests_before_update`, `trg_approval_requests_before_delete` | BEFORE UPDATE and BEFORE DELETE on `approval_requests` | Allow one change only, from pending to decided, and no deletion, so a decision can never be rewritten |
| Audit (6) | `trg_<table>_after_update` | AFTER UPDATE on `accounts`, `users`, `fraud_rules`, `fraud_alerts`, `wallet_limits`, `policies` | Write old and new values to `audit_log` |

**Stored procedures**

| Procedure | What it does | DBMS concepts shown |
| --- | --- | --- |
| `sp_transfer` | Validates the request, locks every account involved, answers a repeated request with the original transfer, checks status, limits, the new-payee cap and funds, works out the fee, and writes the transfer and its ledger lines | Transactions, isolation levels, row locking, error handling with SIGNAL |
| `sp_evaluate_fraud_rules` | Runs every active rule against one transfer and inserts alerts | Procedure called from a trigger, aggregate queries |
| `sp_set_limit` | Changes a wallet's per-transfer or daily limit: lowering applies at once, raising waits 24 hours | Upsert with `INSERT … ON DUPLICATE KEY UPDATE`, time-based rules |
| `sp_freeze_wallet` | Freezes a wallet at once, for its owner or any analyst or admin | Authorization checked inside the database |
| `sp_request_change` | Records a request for a sensitive change after checking that the target exists and the new value is valid | Input validation, one table for five kinds of change |
| `sp_decide_change` | Lets a different analyst or admin approve or reject a request; approval applies the change (unfreeze, reversal, rule, policy or role) in the same transaction | Four-eyes control, `SELECT … FOR UPDATE`, multi-table transaction |
| `sp_review_alert` | Records an analyst's decision; confirmed fraud freezes the sender's wallet in the same transaction | Multi-table transaction |
| `sp_account_statement` | Lists a wallet's entries for a date range with a running balance, showing fees and reversals | Window functions (`SUM() OVER`) |
| `sp_verify_ledger` | Checks that all entries sum to zero, each transfer's lines match it (fee line included), every cached balance matches its entries, and every reversal mirrors its payment | Integrity checking |
| `sp_money_trail` (extended, written and tested) | Traces where money from a flagged wallet went, up to 3 hops, leaving out reversals | Recursive CTE |
| `sp_verify_audit_chain` (extended, planned) | Detects any edited row in a hash-chained audit log | Hashing with `SHA2()` |

**Fraud rules (default thresholds; changes need a second analyst's approval)**

| Rule | Raises an alert when | Severity |
| --- | --- | --- |
| Velocity | 5 or more outgoing transfers from one wallet within 10 minutes (at most one alert per window) | Medium |
| Amount spike | Amount is at least 5 times the wallet's 30-day average (with 3 or more past transfers) and at least ₹2,000 | Medium |
| New payee, large amount | First payment ever to this recipient, and ₹10,000 or more | High |
| Balance drain | Transfer takes 90% or more of the wallet's balance, and ₹5,000 or more | High |

Rules check payments and withdrawals, not deposits or reversals. Rules detect: they flag a completed transfer for review. Limits and the new-payee cap prevent: they refuse a transfer before any money moves. Blocking a transfer because a rule fired is a later extension.

**Policies (defaults; changes need an admin's approval)**

| Policy | Default | Meaning |
| --- | --- | --- |
| Default per-transfer limit | ₹25,000 | Largest single transfer, for a wallet that has not set its own limit |
| Default daily limit | ₹50,000 | Most a wallet can send in any 24 hours, unless it has set its own limit |
| Limit-raise delay | 24 hours | How long a raised limit waits before it applies |
| New-payee cooling period | 24 hours | How long after a recipient is saved or first paid the cap applies |
| New-payee cap | ₹5,000 | Most that can go to one recipient during the cooling period |
| Withdrawal fee | 0.5%, at least ₹5 and at most ₹25 | Charged on top of each withdrawal and credited to the fees account |

Limits apply only to money leaving a wallet. Deposits and reversals are not limited, and reversals pay no fee.

**Scope**

- **Core (for submission):** everything above except the two extended procedures.
- **Extended (if time allows):** money trail; rule accuracy measured on the PaySim synthetic fraud dataset; hash-chained audit log; index timings with `EXPLAIN` on 1 million rows; a deadlock demonstration.
- **Out of scope:** loans, fixed deposits, interest, cheques, bill payments, partial refunds, and real bank or UPI integration.

## 4. Software Requirements

The whole stack is free, runs on one laptop, and uses Python throughout, the same stack the later machine-learning extension will use.

| Layer | Choice | Why |
| --- | --- | --- |
| Frontend technologies | HTML5 and CSS pages rendered with Jinja2 templates, plus a little plain JavaScript for form checks. CSS files are stored locally so the demo works offline in the lab. | Server-rendered pages with no build step |
| Backend technologies | Python 3.12 or newer; FastAPI web framework served by Uvicorn; mysql-connector-python (Oracle's official driver) with a connection pool and parameterized queries; Argon2id password hashing (pwdlib); signed session cookies | Raw SQL keeps the database logic visible (no ORM), and FastAPI is reused in the ML extension |
| Database management system | MySQL Community Server 9.7 LTS (8.4 LTS also works), InnoDB engine, utf8mb4 character set | Transactions, row locks, triggers, stored procedures, window functions and recursive queries; enforced CHECK constraints need 8.0.16 or newer |
| Development tools | MySQL Workbench for modelling and running scripts; VS Code; Git and GitHub; pytest; a Python script for the concurrency test; Claude Code as a coding assistant | Free and standard in industry |
| Hardware | Any laptop with 8 GB RAM and 5 GB free disk, on Windows, macOS or Linux | Everything runs locally |

MySQL 9.7 is the newest long-term support line, and 8.4 remains supported ([Oracle, July 2026](https://blogs.oracle.com/mysql/mysql-july-2026-ga-releases-now-available)). XAMPP ships MariaDB instead of MySQL; its latest release bundles MariaDB 10.4.32 ([Apache Friends](https://www.apachefriends.org/blog/new_xampp_20231119.html)). The schema, demo data and tests also ran on MariaDB 10.11, with two differences: a failed CHECK constraint returns error 4025 instead of 3819, and the least-privilege login script needs MySQL roles, so on XAMPP the app connects as root for local development. XAMPP's MariaDB 10.4 is older but supports every feature the schema uses. The project uses MySQL Community Server unless the faculty requires XAMPP.

## 5. Entity Relationship Model

The model has nine entity types, one of them weak, and thirteen relationships. ACCOUNT has a multivalued attribute, limits, and TRANSFER has a recursive relationship with itself, REVERSES. The only many-to-many relationship is saved payees.

![LedgerGuard ER diagram in Chen notation](er-diagram.png)

**Entities**

| Entity | Kind | Key | Other attributes |
| --- | --- | --- | --- |
| USER | Strong | user_id | full_name, email (candidate key), phone (candidate key), password_hash, role, is_active, created_at |
| ACCOUNT | Strong | account_id | account_no (candidate key), account_type, status, created_at; balance (derived from ledger entries); limits (multivalued and composite: limit_type, current_amount, pending_amount, pending_from) |
| TRANSFER | Strong | transfer_id | idempotency_key (candidate key), amount, fee, note, created_at; transfer_type (derived from the account types and whether it reverses another transfer) |
| LEDGER_ENTRY | Weak, owned by TRANSFER | transfer_id + line_no (partial key) | amount; entry_side (derived from the sign of amount) |
| FRAUD_RULE | Strong | rule_id | rule_code (candidate key), rule_name, description, severity, is_active; thresholds (composite: amount_threshold, count_threshold, window_minutes, factor) |
| FRAUD_ALERT | Strong | alert_id | severity, details, status, reviewed_at, review_note, created_at |
| APPROVAL_REQUEST | Strong | approval_id | change_type, target_id, field_name, new_value, reason, status, requested_at, decided_at, decision_note |
| POLICY | Strong | policy_id | policy_code (candidate key), policy_value, unit, description |
| AUDIT_ENTRY | Strong | audit_id | table_name, record_id, column_name, old_value, new_value, created_at |

**Relationships**

| Relationship | Between | Cardinality | Participation | Meaning |
| --- | --- | --- | --- | --- |
| OWNS | USER, ACCOUNT | 1 : 1 | Partial on both sides: analysts and admins have no wallet, and the two house accounts have no owner | A customer owns one wallet |
| SAVES_PAYEE | USER, ACCOUNT | M : N, with attributes nickname and added_at | Partial on both sides | A user saves wallets to pay again |
| SENDS | ACCOUNT, TRANSFER | 1 : N | Total for TRANSFER | Every transfer has exactly one source account |
| RECEIVES | ACCOUNT, TRANSFER | 1 : N | Total for TRANSFER | Every transfer has exactly one destination account |
| HAS_ENTRY (identifying) | TRANSFER, LEDGER_ENTRY | 1 : N (2 or 3) | Total on both sides | Each transfer owns a debit line, a credit line and, when there is a fee, a fee line |
| POSTS_TO | ACCOUNT, LEDGER_ENTRY | 1 : N | Total for LEDGER_ENTRY | Each entry changes one account's balance |
| REVERSES (recursive) | TRANSFER as original, TRANSFER as reversal | 1 : 1 | Partial on both sides: most payments are never reversed, and only reversals reverse | A reversal undoes exactly one payment, and a payment is reversed at most once |
| RAISES | TRANSFER, FRAUD_ALERT | 1 : N | Total for FRAUD_ALERT | A transfer can raise several alerts, at most one per rule |
| FIRES | FRAUD_RULE, FRAUD_ALERT | 1 : N | Total for FRAUD_ALERT | Each alert comes from one rule |
| REVIEWS | USER, FRAUD_ALERT | 1 : N | Partial on both sides: open alerts have no reviewer yet | An analyst decides an alert |
| REQUESTS | USER, APPROVAL_REQUEST | 1 : N | Total for APPROVAL_REQUEST | An analyst or admin asks for a change |
| DECIDES | USER, APPROVAL_REQUEST | 1 : N | Partial on both sides: pending requests have no checker yet | A different analyst or admin approves or rejects it |
| PERFORMS | USER, AUDIT_ENTRY | 1 : N | Partial on both sides: system actions have no actor | Records who made a logged change |

**Design decisions**

- USER and ACCOUNT are separate entities even though OWNS is one-to-one. Not every user has a wallet, the house accounts have no user, and money data changes under different rules from login data.
- limits is a multivalued, composite attribute of ACCOUNT: a wallet has at most one limit of each type, each with a current and a pending amount. It is not an entity because a limit has no identity or meaning apart from its wallet.
- REVERSES is recursive: one TRANSFER plays the original, the other the reversal. Modelling a reversal as a new transfer, not an edit, keeps the original untouched.
- AUDIT_ENTRY points at the changed row through table_name and record_id, and APPROVAL_REQUEST at what it changes through change_type and target_id. These generic references are not foreign keys, so they are not drawn as relationships.
- POLICY stands alone: it holds system-wide settings that the procedures look up by policy_code.
- balance, transfer_type and entry_side are derived attributes. Section 6 explains why balance is stored and the other two are not.

## 6. Relational Schema Design

Mapping the ER model gives eleven relations and two views. Every relation is in Boyce-Codd normal form (BCNF). Three facts are deliberately stored twice, the cached balance, the ledger's copy of each transfer and a reversal's copy of its payment, and a procedure checks all three (6.5).

**6.1 ER-to-relational mapping rules applied**

The mapping follows the seven-step algorithm in Elmasri and Navathe's *Fundamentals of Database Systems*.

| Step | Rule | Applied to | Result |
| --- | --- | --- | --- |
| 1 | Each strong entity becomes a relation; composite attributes are flattened into their parts | USER, ACCOUNT, TRANSFER, FRAUD_RULE, FRAUD_ALERT, APPROVAL_REQUEST, POLICY, AUDIT_ENTRY | users, accounts, transfers, fraud_rules (thresholds becomes amount_threshold, count_threshold, window_minutes, factor), fraud_alerts, approval_requests, policies, audit_log |
| 2 | A weak entity becomes a relation keyed by its owner's key plus its partial key | LEDGER_ENTRY | ledger_entries, primary key (transfer_id, line_no), transfer_id references transfers |
| 3 | A 1:1 relationship becomes a foreign key on one side | OWNS; REVERSES (recursive) | accounts.user_id references users, UNIQUE keeps it one-to-one, NULL only for the house accounts; transfers.reverses_transfer_id references transfers, UNIQUE allows one reversal per payment, NULL for transfers that are not reversals |
| 4 | A 1:N relationship becomes a foreign key on the N side | SENDS, RECEIVES, POSTS_TO, RAISES, FIRES, REVIEWS, REQUESTS, DECIDES, PERFORMS | transfers.from_account_id, transfers.to_account_id, ledger_entries.account_id, fraud_alerts.transfer_id, fraud_alerts.rule_id, fraud_alerts.reviewed_by, approval_requests.requested_by, approval_requests.decided_by, audit_log.actor_user_id |
| 5 | An M:N relationship becomes its own relation, keyed by both foreign keys | SAVES_PAYEE | payees (user_id, payee_account_id, nickname, added_at) |
| 6 | A multivalued attribute becomes its own relation holding the owner's key and the attribute's parts | limits of ACCOUNT | wallet_limits (account_id, limit_type, current_amount, pending_amount, pending_from), primary key (account_id, limit_type) because a wallet has one limit of each type |
| 7 | A relationship among three or more entities becomes its own relation | None in this model | None |
| Derived | A derived attribute is not stored unless there is a reason | balance, transfer_type, entry_side | balance is stored as a checked cache (6.5); transfer_type is computed by the view v_transfer_details; entry_side is read from the sign of amount |

For OWNS, both sides participate partially, so the foreign key could sit on either side. It sits in accounts because the owner is a property of the wallet. For REVERSES, it sits on the reversal: the original payment is recorded first and, since transfers are append-only, can never be updated to point forward.

**6.2 Final relations**

Primary-key attributes are in bold. accounts.user_id and transfers.reverses_transfer_id may be NULL, so they are unique only among the rows that have a value.

| Relation | Attributes | Foreign keys | Unique keys |
| --- | --- | --- | --- |
| users | **user_id**, full_name, email, phone, password_hash, role, is_active, created_at | None | email; phone |
| accounts | **account_id**, account_no, user_id, account_type, status, balance, created_at | user_id → users | account_no; user_id |
| wallet_limits | **account_id**, **limit_type**, current_amount, pending_amount, pending_from | account_id → accounts | None |
| payees | **user_id**, **payee_account_id**, nickname, added_at | user_id → users; payee_account_id → accounts | (user_id, nickname) |
| transfers | **transfer_id**, idempotency_key, from_account_id, to_account_id, amount, fee, reverses_transfer_id, note, created_at | from_account_id → accounts; to_account_id → accounts; reverses_transfer_id → transfers | idempotency_key; reverses_transfer_id |
| ledger_entries | **transfer_id**, **line_no**, account_id, amount | transfer_id → transfers; account_id → accounts | (account_id, transfer_id) |
| fraud_rules | **rule_id**, rule_code, rule_name, description, severity, amount_threshold, count_threshold, window_minutes, factor, is_active | None | rule_code |
| fraud_alerts | **alert_id**, transfer_id, rule_id, severity, details, status, reviewed_by, reviewed_at, review_note, created_at | transfer_id → transfers; rule_id → fraud_rules; reviewed_by → users | (transfer_id, rule_id) |
| policies | **policy_id**, policy_code, policy_value, unit, description | None | policy_code |
| approval_requests | **approval_id**, change_type, target_id, field_name, new_value, reason, status, requested_by, requested_at, decided_by, decided_at, decision_note | requested_by → users; decided_by → users | None |
| audit_log | **audit_id**, table_name, record_id, column_name, old_value, new_value, actor_user_id, created_at | actor_user_id → users | None |

Two views compute derived data. v_transfer_details joins each transfer to both accounts and owners and computes transfer_type (DEPOSIT, PAYMENT, WITHDRAWAL or REVERSAL). v_effective_limits gives each wallet's limits in force right now: a pending raise whose time has come, else the wallet's own value, else the default from policies.

![Relational schema diagram](schema-diagram.png)

**6.3 Integrity constraints**

- A wallet's balance can never go below zero, and neither can the fees account's. The system account may, because it mirrors money that came in from outside.
- A wallet must have an owner, and the two house accounts must not.
- A transfer's amount is above zero and its two accounts differ. A fee is never negative, and a reversal carries no fee.
- A ledger entry's amount is never zero (below zero is a debit, above zero a credit), and its line number runs from 1 to 9.
- A limit is above zero, and a pending raise has both an amount above zero and a start time, or neither.
- Each fraud rule has the thresholds its logic reads; none is negative, counts and windows are at least 1, and a balance-drain share cannot exceed 1.
- A policy code must be one the procedures know; a value cannot be negative, and a percentage cannot exceed 100.
- An alert's reviewer and review time are filled exactly when the alert has been decided. The same holds for an approval request's checker, who must differ from the person who asked (the four-eyes rule).
- An approval request carries exactly the fields its change type needs, and an audit row names one of the six audited tables.
- Phone numbers, email addresses and account numbers have format checks.
- Foreign keys have no cascading actions, so InnoDB refuses to delete any row that another row references. Users are deactivated and wallets frozen instead.

Indexes serve the queries that run on every transfer: (from_account_id, created_at) for the velocity and spike rules and the daily limit, (from_account_id, to_account_id) for the new-payee rule and cap, (account_id, transfer_id) for statements, (status, created_at) for the alert queue, and (status, requested_at) for the approvals queue.

**6.4 Normalization**

The starting point is the spreadsheet ledger from Section 2: one row per transfer, with both parties' details copied into every row and a group of fraud flags per transfer.

`TransferSheet(transfer_no, date_time, sender_name, sender_phone, sender_wallet_no, sender_balance, receiver_name, receiver_phone, receiver_wallet_no, amount, type, {rule_code, rule_name, flag_status, analyst_name})`

1. **First normal form (1NF): atomic values, no repeating groups.** The braces mark a repeating group, because one transfer can trip several rules. It moves to its own relation, giving `Transfer(transfer_no, …)` and `Flag(transfer_no, rule_code, rule_name, flag_status, analyst_name)` with key (transfer_no, rule_code).
2. **Second normal form (2NF): no attribute depends on part of a composite key.** In Flag, rule_name depends on rule_code alone, not on the whole key. Rules therefore get their own relation, fraud_rules, which also holds their thresholds and severity. The same test keeps the date out of ledger_entries: its key is (transfer_id, line_no), and a date there would depend on transfer_id alone.
3. **Third normal form (3NF): no non-key attribute depends on another non-key attribute.** In Transfer, sender_wallet_no determines sender_name, sender_phone and sender_balance. Those move to accounts and users, and transfers keeps only the two account ids. The type is determined by the two account types, so it is not stored at all; the view computes it. In Flag, analyst_name depends on the reviewer, so fraud_alerts stores only reviewed_by. A ledger line's side, debit or credit, follows from the sign of its amount, so it is not stored either.
4. **BCNF: every determinant is a candidate key.** The table below lists each relation's functional dependencies. Every left-hand side is a key, so all eleven relations are in BCNF, and therefore also in 3NF, 2NF and 1NF.

| Relation | Functional dependencies |
| --- | --- |
| users | user_id → all; email → all; phone → all |
| accounts | account_id → all; account_no → all; user_id → all (for wallets) |
| wallet_limits | (account_id, limit_type) → current_amount, pending_amount, pending_from |
| payees | (user_id, payee_account_id) → nickname, added_at; (user_id, nickname) → payee_account_id, added_at |
| transfers | transfer_id → all; idempotency_key → all; reverses_transfer_id → all (for reversals) |
| ledger_entries | (transfer_id, line_no) → account_id, amount; (transfer_id, account_id) → line_no, amount |
| fraud_rules | rule_id → all; rule_code → all |
| fraud_alerts | alert_id → all; (transfer_id, rule_id) → all |
| policies | policy_id → all; policy_code → all |
| approval_requests | approval_id → all |
| audit_log | audit_id → all |

Four details come up in viva questions. First, fraud_alerts keeps its own severity: it records the severity when the alert fired, which rule_id alone does not determine once the rule is edited. Second, audit_log stores one row per changed column instead of a JSON document, so every value stays atomic. Third, approval_requests.target_id names an account, a transfer, a rule, a policy or a user depending on change_type, so it cannot be a foreign key; sp_request_change checks that the target exists instead. Fourth, fraud_alerts.created_at matches its transfer's time today, because the rules run inside the transfer's own trigger. It records when the alert was raised, though, which a later batch rule or the machine-learning model of the next phase can do hours afterwards, so transfer_id does not determine it.

**6.5 Deliberate redundancy**

- **accounts.balance** equals the sum of that account's ledger entries, so storing it is redundant. It is kept so that reading a balance is one row lookup instead of a sum over the whole history. Only the ledger trigger writes it, the app's database login cannot, a CHECK blocks negative wallet balances, and sp_verify_ledger compares it with the ledger on demand.
- **ledger_entries** restates each transfer's accounts, amount and fee from the accounting side: line 1 carries the amount plus the fee, line 2 the amount, and line 3 the fee. Keeping the ledger separate is what let a withdrawal gain a fee line without changing how balances are kept. sp_verify_ledger checks that every transfer's lines match it.
- **A reversal** restates its payment's two wallets, swapped, and its amount. That keeps it an ordinary transfer, which the same ledger, statement and balance code handle, and sp_verify_ledger checks that every reversal mirrors its payment.

## 7. Development Plan and Testing

The database layer is written and passes 87 automated tests. What remains is the web application, the race demonstration and the report, in three more milestones.

| Milestone | What gets built | Done when |
| --- | --- | --- |
| 1. Database (written and tested) | schema.sql (11 tables, 2 views, 16 triggers, 9 procedures), demo data, the least-privilege app login, 87 tests | The same tests pass against MySQL 9.7 on the development laptop |
| 2. Customer screens | FastAPI application: register and log in, dashboard, add money, withdraw with the fee shown, send money, payees, spending limits, freeze my wallet, statement | Every customer action works in the browser, and every database error shows a clear message |
| 3. Staff screens | Alert queue and review; change requests and the approvals queue (unfreeze, reversal, rule, policy, role); policy settings; ledger health check; audit log viewer | The demonstration below runs end to end on the demo data |
| 4. Race demonstration and report | A script that runs 500 simultaneous transfers against a naive version and against sp_transfer; screenshots; final report | The naive version loses money and sp_transfer loses none |
| Extended (optional) | Money-trail page (procedure already written and tested), rule accuracy on the PaySim dataset, index timings with EXPLAIN on 1 million rows, hash-chained audit log, deadlock demonstration | Each produces one measured result |

**Testing**

| Test suite | What it proves | Status |
| --- | --- | --- |
| test_database.py, 30 tests | Transfers and the books, validation errors, idempotent retries, frozen wallets, append-only guards, CHECK constraints, tamper detection, each fraud rule firing and not firing, alert review, statements | Passing on MySQL 8.0.46 and MariaDB 10.11 |
| test_features.py, 33 tests | Fees, limits and the raise delay, the new-payee cap, reversals, maker-checker approvals, policy and role changes; when two checkers decide one request at the same moment, exactly one wins | Passing on both |
| test_concurrency.py, 3 tests | 500 mixed payments, withdrawals and deposits from 20 threads: no deadlocks, not one rupee lost or created, and fees add up; 8 simultaneous retries of one request pay once; alert reviews, reversals and unfreezes racing payments on the same wallets cause no deadlocks | Passing on both |
| test_privileges.py, 18 tests | The app's database login cannot write balances, transfers, ledger rows, alerts, limits, rules, policies, roles or approvals directly, but works through the procedures | Passing on MySQL |
| test_extended.py, 3 tests | The money trail follows funds through a go-between wallet, stops at the hop limit and leaves out reversals | Passing on both |
| Web tests (to build) | Each page and error message, using FastAPI's test client | Milestones 2 and 3 |

The tests ran on MySQL 8.0.46, the newest MySQL available in the test environment. The schema uses nothing newer than MySQL 8.0.16, so it should run unchanged on 8.4 and 9.7; milestone 1 confirms this on the development laptop. On MariaDB every suite except the privilege tests runs: 69 tests.

**Demonstration plan (about 8 minutes)**

1. Log in as Priya, a customer: the dashboard, and the statement with its running balance and a withdrawal's ₹5 fee.
2. Double-click Send: exactly one transfer is recorded.
3. Spending controls: Rohan tries to send ₹2,500 and is refused, above the ₹2,000 limit he set himself. Kabir tries to send ₹6,000 to Rohan, whom he has never paid, and the ₹5,000 new-payee cap refuses it. Ananya's raise to ₹1,00,000 is still waiting out its 24 hours.
4. Log in as Vikram, an analyst: four open alerts, one per rule, each with its reason. Confirm the balance-drain alert; Aarav's wallet freezes, the audit log shows who froze it, and Aarav's next payment is refused.
5. Vikram asks to unfreeze Aarav's wallet. The approvals queue gives him no Approve button, and a forged approval is refused by the database. Sneha, a second analyst, approves it, and the wallet is active again.
6. Sneha approves Vikram's waiting request to reverse Rohan's duplicate ₹300 dinner payment: a reversal appears on both statements, linked to the original.
7. Run the race demonstration: the naive version loses money and sp_transfer does not.
8. Run the ledger health check: every row passes. Change Priya's balance by hand in MySQL Workbench and run it again: the check fails and names the problem.

## References

1. R. Elmasri and S. B. Navathe, *Fundamentals of Database Systems*, Pearson. ER-to-relational mapping algorithm and normal forms.
2. Oracle, [MySQL July 2026 GA Releases Now Available](https://blogs.oracle.com/mysql/mysql-july-2026-ga-releases-now-available), 31 July 2026.
3. Apache Friends, [New XAMPP release 8.2.12, 8.1.25 and 8.0.30](https://www.apachefriends.org/blog/new_xampp_20231119.html), 19 November 2023.
