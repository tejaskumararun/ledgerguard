# LedgerGuard

A digital wallet built on MySQL with a FastAPI web app. Customers add money, withdraw,
send money and view statements. Analysts review fraud alerts, admins set the default
limits, and sensitive changes (unfreezing a wallet, changing a role) need approval from a
second staff member.

## Database

- 11 tables, 1 view (`v_transfer_details`)
- 3 stored procedures: `sp_transfer`, `sp_review_alert`, `sp_account_statement`
- 5 triggers: balance update on `ledger_entries`, fraud check on `transfers`,
  audit log on `accounts` and `users`, and `trg_transfers_before_delete`, which stops a
  transfer being deleted
- Double-entry ledger: every transfer has a debit line and a credit line, so the ledger sums to zero.

ER diagram: `docs/er-diagram.png`. Relational schema: `docs/schema-diagram.png`.

## Setup

```
mysql -u root -p -e "source db/schema.sql"
mysql -u root -p -e "source db/seed.sql"
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and set `LG_DB_PASSWORD`. Then run:

```
uvicorn app.main:app --reload
```

and open http://127.0.0.1:8000

## Demo logins (password `demo1234`)

| Role | Email |
| --- | --- |
| Customer | aarav@example.com, priya@example.com, rohan@example.com, ananya@example.com, kabir@example.com |
| Analyst | analyst@example.com, analyst2@example.com |
| Admin | admin@example.com, admin2@example.com |
