# Using LedgerGuard

This guide takes you from a fresh machine to a running LedgerGuard, then through everything you can do with it: the web app for customers, analysts and admins, the tests, and the race demonstration. You need no earlier knowledge of the project.

LedgerGuard is a digital wallet. All of its money rules live in a MySQL database (stored procedures, triggers, constraints); a small Python web app (FastAPI) puts pages in front of them. The money is simulated: "adding money" moves it from a pretend outside bank.

Commands are shown for **Windows PowerShell**. Where macOS or Linux differ, the other version is given too. Run every command from the project folder (the one that holds this file).

---

## 1. What you need

| Tool | Version | Notes |
| --- | --- | --- |
| MySQL Community Server | 8.0.16 or newer (8.4 or 9.7 LTS recommended) | Note the `root` password you choose during install. XAMPP's MariaDB also works, with limits: see section 11 |
| The `mysql` command-line client | comes with MySQL Server | Must be on your PATH (step 2.2) |
| Python | 3.12 or newer | Tested on 3.14 |
| Git | any | To get the code |
| A web browser | any | The app runs at http://127.0.0.1:8000 |

MySQL Workbench is optional but handy for looking at the data.

---

## 2. One-time setup

### 2.1 Get the code

```powershell
git clone <the repository URL> ledgerguard
cd ledgerguard
```

### 2.2 Put the `mysql` client on your PATH

Check first:

```powershell
mysql --version
```

If PowerShell says it doesn't know `mysql`, add MySQL's `bin` folder to your user PATH (adjust the version in the path to the one you installed), then **open a new terminal**:

```powershell
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";C:\Program Files\MySQL\MySQL Server 8.0\bin", "User")
```

On macOS with Homebrew it is usually already on the PATH; otherwise add `/usr/local/mysql/bin` (or Homebrew's `mysql/bin`) to your shell's PATH.

### 2.3 Create a virtual environment and install the packages

Windows:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

If PowerShell refuses to run `Activate.ps1`, you can skip activating and call `.\.venv\Scripts\python.exe` directly wherever this guide says `python`.

### 2.4 Create your `.env` file

The app and the tests read their settings from a file called `.env`. Copy the example:

```powershell
Copy-Item .env.example .env
```

(macOS / Linux: `cp .env.example .env`)

Open `.env` in an editor and fill in three things:

| Setting | What to put |
| --- | --- |
| `LG_DB_PASSWORD` | A password you make up for the app's own database login, for example `Wallet-app-2026!`. You will use the same value in step 2.6 |
| `LG_SECRET_KEY` | A long random string that signs login cookies. Generate one with the command below and paste it in |
| `LG_TEST_DB_PASSWORD` | Your MySQL **root** password (the tests create and drop their own database) |

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Leave the other settings as they are. Never commit `.env`; it is already in `.gitignore`.

### 2.5 Load the database

**Ubuntu / WSL only:** if MySQL isn't installed yet, install it and set a root password first (choose your own in place of `<your-password>`, and use the same one for `LG_TEST_DB_PASSWORD` in `.env`):

```bash
sudo apt update && sudo apt install -y mysql-server
sudo service mysql start
sudo mysql -e "ALTER USER 'root'@'localhost' IDENTIFIED WITH caching_sha2_password BY '<your-password>'; FLUSH PRIVILEGES;"
```

Then run the commands below from the project folder. They are the same in every shell.

Three scripts, always in this order. Each asks for your MySQL **root** password.

```powershell
mysql -u root -p -e "source db/schema.sql"
```

```powershell
mysql -u root -p -e "source db/seed.sql"
```

- `schema.sql` **deletes and recreates** the `ledgerguard` database: 11 tables, 2 views, 16 triggers, 9 procedures, plus the fraud rules and policies.
- `seed.sql` adds demo users, wallets and 20 days of history, including suspicious transfers for the analysts to review: six alerts, three of the payments on hold.

(PowerShell has no `<` redirection, which is why the scripts are loaded with `-e "source …"`. That form works in every shell.)

### 2.6 Create the app's database login

The web app does **not** connect as root. It uses a restricted login, `ledgerguard_app`, which can read everything but can change money only by calling the stored procedures.

1. Open `db/app_user.sql` and replace both occurrences of `change-this-password` with the same value you put in `.env` as `LG_DB_PASSWORD`.
2. Run it:

   ```powershell
   mysql -u root -p -e "source db/app_user.sql"
   ```

3. Put the placeholder back so your password is never committed:

   ```powershell
   git checkout -- db/app_user.sql
   ```

**Re-run this step after every reload of `schema.sql`.** MySQL keeps grants after a database is dropped, so the script rebuilds the login against the new tables.

Setup is done.

---

## 3. Start and stop the app

```powershell
python -m uvicorn app.main:app --reload
```

Wait for `Application startup complete.`, then open **http://127.0.0.1:8000**.

- `--reload` restarts the app when you edit its code. Leave it out for a demo.
- To stop the app, press **Ctrl+C** in that terminal.
- The app connects to the database the moment it starts. If it can't, it stops at once with the reason (see section 10), so a browser showing "connection failed" means the app isn't running.

---

## 4. Demo logins

Every demo password is **`demo1234`**.

| Email | Name | Role | Good for |
| --- | --- | --- | --- |
| `priya@example.com` | Priya Nair | customer | A normal wallet with history, a withdrawal fee, saved payees |
| `rohan@example.com` | Rohan Mehta | customer | Has lowered his own per-transfer limit to ₹2,000 |
| `kabir@example.com` | Kabir Singh | customer | Has never paid Rohan (new-payee cap) |
| `ananya@example.com` | Ananya Iyer | customer | Has a daily-limit raise waiting to apply, and a ₹12,000 payment on hold |
| `aarav@example.com` | Aarav Sharma | customer | Tried a large withdrawal that is on hold for review |
| `analyst@example.com` | Vikram Rao | analyst | Reviews alerts; has filed two requests |
| `analyst2@example.com` | Sneha Kulkarni | analyst | The "second person" for Vikram's requests |
| `admin@example.com` | Meera Joshi | admin | Users, policies, audit log |
| `admin2@example.com` | Arjun Desai | admin | The second admin, for approving role and policy changes |

Demo wallet numbers, for sending money or saving payees:

| Owner | Wallet number |
| --- | --- |
| Aarav | 4721093856 |
| Priya | 5830461279 |
| Rohan | 6194827305 |
| Ananya | 7362059184 |
| Kabir | 8047315962 |

You can also register a new customer at http://127.0.0.1:8000/register; they start with an empty wallet.

After logging in, customers land on their **dashboard**, analysts on the **alert queue**, and admins on the **approvals** page. **Log out** is at the top right.

---

## 5. Using the app as a customer

| Page | How to get there | What you can do |
| --- | --- | --- |
| Dashboard | after login | Available balance, wallet number, any payments on hold, both spending limits (and any raise waiting to apply), the last 10 entries. Click a date to open its receipt |
| Add money | **Add money** | Move money in "from your bank". No limits apply |
| Withdraw | **Withdraw** | Enter an amount, press **Review** to see the fee (0.1% of the amount, at most ₹25) and the total, then **Confirm** |
| Send | **Send** | Pay a wallet by number or pick a saved payee; add a note (up to 140 characters) |
| Payees | **Payees** | Save wallets with a nickname, pay them with one click, remove them |
| Limits | **Limits** | Change your per-transfer or daily limit. Lowering applies at once; raising waits 24 hours |
| Statement | **Statement** | Any date range (default: last 30 days) with a running balance; **Download CSV** |
| Freeze my wallet | **Freeze my wallet** | Stops all money in and out at once ("I lost my phone"). Only staff can unfreeze it, and it takes two of them |

Things worth trying:

- **Double-click Send.** Both clicks land on the same receipt and the money moves once.
- **Refresh a receipt.** Nothing is sent again.
- **Hit the controls on purpose.** As Rohan, send ₹2,500 to Priya: refused by his own ₹2,000 limit. As Kabir, send ₹6,000 to Rohan: refused, because a new recipient can get at most ₹5,000 in the first 24 hours. Try sending more than you have.

Every refusal shows a plain message, and nothing moves.

**Payments on hold.** A payment that looks very suspicious (a HIGH fraud alert: a large first payment to someone, most of your balance at once, or a second different alert within an hour) is not refused: it is put on hold. The receipt says "On hold", the money stays in your wallet but is reserved (the dashboard shows it, and you can't spend it twice), and it moves only when an analyst marks the alert a false alarm. If they confirm fraud, the receipt says "Stopped" and the money is free again. The person you paid sees nothing until it completes. Log in as Ananya to see one.

---

## 6. Using the app as an analyst

Log in as `analyst@example.com` (Vikram). The bar under the top bar has **Alerts**, **Approvals** (with a count of requests waiting), **Rules** and **Ledger check**.

| Task | Where | How |
| --- | --- | --- |
| Review alerts | **Alerts** | Open alerts first, most severe first. Filter by status or rule. Click an alert's number |
| Decide an alert | alert page | Choose **Confirm fraud** (freezes the sender's wallet immediately) or **False alarm**, add a note, **Record decision**. For a payment **on hold** (marked in the queue), confirming fraud stops it; the false alarm that clears its last open alert releases it, and the money moves at that moment. The labels on the page say which will happen |
| Look at a wallet | the sender's name on an alert page | Balance, limits, recent entries, alerts. **Freeze wallet now** freezes it at once |
| Request an unfreeze | a frozen wallet's page | Give a reason, **Request unfreeze**. Someone else must approve it |
| Request a reversal | a payment's page (click **Transfer N** on an alert) | Give a reason, **Request reversal**. Sends the money back once a second person approves |
| Approve or reject | **Approvals** | Add an optional note, then **Approve** or **Reject**. You never get buttons on your own requests |
| See past decisions | **Approvals** → **Decided requests** | Who asked, who decided, the note |
| Change a fraud rule | **Rules** → **Request a change** | One setting per request, with a reason. Applies when a second analyst or admin approves |
| Check the books | **Ledger check** | Five checks, each PASS or FAIL. All PASS means every rupee is accounted for, and every wallet still holds what its payments on hold reserve |

To see the two-person rule work: as Vikram, request an unfreeze; log out; log in as `analyst2@example.com` (Sneha) and approve it in **Approvals**.

---

## 7. Using the app as an admin

Admins can do everything analysts can, plus three pages in the staff bar:

| Page | What you can do |
| --- | --- |
| **Users** | See every user, their role, whether their login is active, and their wallet. **Disable** or **Enable** a login (immediate; you can't disable yourself). **Change role** files a request a second admin must approve. **Add a staff login** creates the person as a customer and files a role request for them |
| **Policies** | The 8 system settings (default limits, the raise delay, the new-payee cap and period, the withdrawal fee). Changing one files a request that only a **different admin** can approve; it applies the moment it is approved |
| **Audit log** | Every change to wallets, users, rules, policies, limits and alert decisions, newest first, with old and new values and who made it. Filter by table and record; **Older** pages back |

Role and policy changes need an admin to approve, and never the admin who asked. Log in as `admin2@example.com` (Arjun) to approve Meera's requests.

---

## 8. Resetting the demo data

The demo data is relative to the moment you load it: the suspicious transfers happened "in the last hour", and Ananya's limit raise applies "in about 22 hours". After a day or two, or after you have clicked around, reload it:

```powershell
mysql -u root -p -e "source db/schema.sql"
```

```powershell
mysql -u root -p -e "source db/seed.sql"
```

Then repeat step 2.6 (`app_user.sql` with your password, then `git checkout -- db/app_user.sql`) and restart the app.

Always reload all three together: `seed.sql` fails on a database that already has data (error 1062, "Duplicate entry"), and the app login breaks after a schema reload until `app_user.sql` runs again.

Anything you do in the app is permanent until you reload: transfers, the ledger and the audit log can't be edited or deleted, by design.

---

## 9. Tests and the race demonstration

### 9.1 Run the tests

```powershell
python -m pytest tests -q
```

Expect **430 passed** in about 4 to 7 minutes. Each test builds its own fresh database, `ledgerguard_test`, as root (using `LG_TEST_DB_PASSWORD`), so the tests never touch your demo data. The `mysql` client must be on your PATH.

While working on one area, run just its file, for example:

```powershell
python -m pytest tests/web/test_send.py -q
```

| Folder or file | Covers |
| --- | --- |
| `tests/test_*.py` | The database: transfers, fees, limits, fraud rules, approvals, concurrency, the app login's restrictions |
| `tests/web/` | Every page, every error message, forged requests, and `test_demo.py`, which runs the whole demonstration end to end |
| `tests/test_race_script.py` | The race demonstration's harness |

### 9.2 Run the race demonstration

This runs the same 500 simultaneous transfers (20 threads × 25) twice: once against a naive "read the balance, check it in Python, write it back" bank, and once through LedgerGuard.

```powershell
python scripts/race_test.py --runs 5
```

It prints a table, then saves `docs/race-result.png` (a chart) and `docs/race-result.md` (the same numbers as a table), overwriting earlier ones. Expect the naive bank to create or lose money in most runs while LedgerGuard ends at exactly ₹0.00 with every ledger check passing. The naive numbers vary from run to run, because threads interleave differently each time.

| Option | Default | Meaning |
| --- | --- | --- |
| `--runs N` | 1 | Repeat each setting N times |
| `--think-ms 0 5` | `0 5` | The naive bank's pause between reading and writing, one run per value |
| `--threads`, `--per-thread` | 20, 25 | The workload's size |
| `--seed` | 42 | The same seed gives the same 500 transfers |
| `--no-save` | off | Print only; save no chart or table |

The script uses only two scratch databases, `ledgerguard_race` and `ledgerguard_test`, and refuses to touch any other.

### 9.3 Optional: the money trail

An extra procedure follows money out of a wallet through up to three hops. It has no page in the app; load it and call it from MySQL Workbench or the `mysql` client:

```powershell
mysql -u root -p -e "source db/extended/money_trail.sql"
```

```sql
CALL ledgerguard.sp_money_trail(4, NOW() - INTERVAL 30 DAY, 3);   -- from Priya's wallet (account_id 4)
```

---

## 10. Troubleshooting

| What you see | Why | Fix |
| --- | --- | --- |
| Browser: "connection failed" / "can't reach this page" | The app isn't running, or stopped during startup | Look at the terminal where you started it; the reason is printed there. See the rows below |
| `Access denied for user 'ledgerguard_app'` (error 1045) at startup | `app_user.sql` hasn't run since the last `schema.sql` load, or its password differs from `LG_DB_PASSWORD` | Step 2.6, with exactly the value from `.env` (watch for spaces or quotes) |
| `LG_SECRET_KEY in .env must be at least 32 characters` | The secret key is still `replace-me` or too short | Generate one (step 2.4) and paste it into `.env` |
| `[WinError 2] The system cannot find the file specified` from the tests or the race script | The `mysql` client isn't on your PATH | Step 2.2, then open a new terminal |
| `ERROR 1062 … Duplicate entry '1' for key 'users.PRIMARY'` when loading `seed.sql` | The demo data is already loaded | Reload all three scripts in order (section 8) |
| `mysql` asks for a password and rejects it | Wrong root password | Use the password set when installing MySQL |
| `[Errno 10048]` / "address already in use" | Something else, often an earlier copy of the app, is using port 8000 | Stop the other copy, or start on another port: `python -m uvicorn app.main:app --port 8001` |
| Tests fail with "Access denied for user 'root'" | `LG_TEST_DB_PASSWORD` is wrong or empty | Put your root password in `.env` |
| The dashboard says Ananya's raise already applied, or alerts are days old | The demo data is old | Reload it (section 8) |
| A page says "Your wallet is frozen" | You (or an analyst) froze it | An analyst requests an unfreeze and a second analyst approves it (section 6), or reload the demo data |

---

## 11. Using XAMPP (MariaDB) instead of MySQL

XAMPP ships MariaDB, which runs the schema, the demo data and most tests, with three differences:

- **Skip `app_user.sql`**: it uses MySQL roles. Instead, let the app connect as root by setting `LG_DB_USER=root` and `LG_DB_PASSWORD=<your root password>` in `.env`. Fine for local use, but the app then loses its least-privilege protection.
- **Run the tests without the privilege suite:** `python -m pytest tests -q --ignore=tests/test_privileges.py`. The database tests pass on MariaDB 10.11; the web tests have only been run on MySQL.
- XAMPP's `mysql.exe` lives in `C:\xampp\mysql\bin`; put that on your PATH instead.

---

## 12. Where things are

```
app/                 the web app
  main.py            starts the app, error pages
  db.py              database connection, procedure calls, error messages
  security.py        passwords, login sessions, role checks, CSRF
  formatting.py      reading amounts, the fee preview, ₹ formatting
  routers/           the pages: auth, customer, analyst, approvals, admin
  templates/         the HTML pages
  static/style.css   the one stylesheet (no internet needed)
db/
  schema.sql         the database: tables, views, triggers, procedures
  seed.sql           demo data
  app_user.sql       the app's restricted database login
  extended/          the optional money-trail procedure
scripts/race_test.py the race demonstration
tests/               database tests; tests/web/ for the web app
docs/
  SPEC.md            the full technical specification
  PROPOSAL.md        the project proposal: ER model, schema design, normalization
  race-result.png    the latest race chart (and race-result.md, its numbers)
  er-diagram.png, schema-diagram.png
```

For how and why things work, read `docs/SPEC.md`. The demonstration script, about 8 minutes and step by step, is its section 7.
