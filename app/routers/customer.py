"""Customer pages. The wallet is always user["account_id"], taken from the
logged-in user, never from a form or URL."""
import csv
import io
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import mysql.connector
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response

from app.db import (call_procedure, call_set_limit, call_transfer, fetch_all, fetch_one,
                    get_conn, user_message)
from app.formatting import inr, parse_amount, when, withdrawal_fee
from app.security import require_customer, verify_csrf
from app.templating import flash, render

router = APIRouter()


def new_request_key() -> str:
    """A fresh key for each money form, generated on GET. Every POST of that
    form (a double-click, a retry) carries the same key, so sp_transfer pays once."""
    return uuid.uuid4().hex


def run_transfer(request, conn, template, context, request_key,
                 from_account_id, to_account_id, amount, note=None, messages=None):
    """Moves money through sp_transfer (rule 1), then redirects (303) to the
    receipt, so refreshing the page can't resubmit. A refusal the user can act
    on (funds, limits, frozen) is shown on the form; anything else is a bug and
    goes to the generic error page. `messages` lets a page reword an errno."""
    try:
        transfer_id, result = call_transfer(conn, request_key, from_account_id,
                                            to_account_id, amount, note)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        message = (messages or {}).get(err.errno, message)
        return render(request, template, {**context, "error": message}, status_code=status)
    if result == "REPLAYED":
        flash(request, "This was already done, so nothing was charged again. Here is the receipt.")
    return RedirectResponse(f"/transfers/{transfer_id}", status_code=303)


def effective_limits(conn, account_id) -> dict:
    """{'PER_TRANSFER': row, 'DAILY': row}. The view decides which limit is in
    force (a due raise, the wallet's own, or the default) the same way
    sp_transfer does, so a page always shows the limit the procedure enforces."""
    return {row["limit_type"]: row for row in fetch_all(
        conn,
        "SELECT limit_type, effective_amount, pending_amount, pending_from, is_default "
        "FROM v_effective_limits WHERE account_id = %s",
        (account_id,))}


@router.get("/dashboard")
def dashboard(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    account_id = user["account_id"]
    account = fetch_one(conn,
                        "SELECT account_no, status, balance FROM accounts WHERE account_id = %s",
                        (account_id,))
    limits = effective_limits(conn, account_id)
    # Ledger lines carry the signed amount from this wallet's side (a
    # withdrawal's includes its fee). The (account_id, transfer_id) unique key
    # lets MySQL read the newest 10 straight from the index, without a sort.
    entries = fetch_all(
        conn,
        "SELECT d.transfer_id, d.created_at, d.transfer_type, d.note, d.fee, le.amount, "
        "       IF(le.amount < 0, d.to_name, d.from_name) AS counterparty "
        "FROM ledger_entries le "
        "JOIN v_transfer_details d ON d.transfer_id = le.transfer_id "
        "WHERE le.account_id = %s "
        "ORDER BY le.transfer_id DESC LIMIT 10",
        (account_id,))
    return render(request, "dashboard.html",
                  {"account": account, "limits": limits, "entries": entries})


# -- deposit -----------------------------------------------------------------------

@router.get("/deposit")
def deposit_form(request: Request, user: dict = Depends(require_customer)):
    return render(request, "deposit.html", {"request_key": new_request_key()})


@router.post("/deposit", dependencies=[Depends(verify_csrf)])
def deposit(request: Request, amount: str = Form(""), request_key: str = Form(""),
            user: dict = Depends(require_customer), conn=Depends(get_conn)):
    # Re-rendering keeps the same key: a refused deposit wrote nothing, so the
    # key is still unused, and a retry after fixing the amount is still one payment.
    context = {"request_key": request_key, "amount": amount}
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:
        return render(request, "deposit.html", {**context, "amount_error": str(err)},
                      status_code=400)
    # "From your bank" is the SYSTEM account; the wallet comes from the session
    return run_transfer(request, conn, "deposit.html", context, request_key,
                        request.app.state.house["SYSTEM"], user["account_id"], value,
                        messages={5005: "Your wallet is frozen, so money can't be added. "
                                        "Contact support."})


# -- withdraw ----------------------------------------------------------------------

def fee_policy(conn) -> dict:
    """The three fee policies, read on every request, so an approved policy
    change shows up at once. percent_text is '0.5', not '0.50' or '5E-1'."""
    rows = fetch_all(conn,
                     "SELECT policy_code, policy_value FROM policies WHERE policy_code IN (%s, %s, %s)",
                     ("WITHDRAWAL_FEE_PERCENT", "WITHDRAWAL_FEE_MIN", "WITHDRAWAL_FEE_MAX"))
    values = {row["policy_code"]: row["policy_value"] for row in rows}
    percent = values["WITHDRAWAL_FEE_PERCENT"]
    return {"percent": percent, "percent_text": format(percent.normalize(), "f"),
            "minimum": values["WITHDRAWAL_FEE_MIN"], "maximum": values["WITHDRAWAL_FEE_MAX"]}


def withdraw_context(conn, user, request_key, amount=""):
    balance = fetch_one(conn, "SELECT balance FROM accounts WHERE account_id = %s",
                        (user["account_id"],))["balance"]
    return {"request_key": request_key, "amount": amount, "balance": balance,
            "fee": fee_policy(conn)}


@router.get("/withdraw")
def withdraw_form(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return render(request, "withdraw.html", withdraw_context(conn, user, new_request_key()))


@router.post("/withdraw", dependencies=[Depends(verify_csrf)])
def withdraw_review(request: Request, amount: str = Form(""), request_key: str = Form(""),
                    user: dict = Depends(require_customer), conn=Depends(get_conn)):
    """Step 1 of 2: show the amount, the fee and the total. Moves no money."""
    context = withdraw_context(conn, user, request_key, amount)
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:
        return render(request, "withdraw.html", {**context, "amount_error": str(err)},
                      status_code=400)
    fee = context["fee"]
    preview = withdrawal_fee(value, fee["percent"], fee["minimum"], fee["maximum"])
    return render(request, "withdraw_confirm.html",
                  {"request_key": request_key, "amount": value, "fee_amount": preview,
                   "total": value + preview})


@router.post("/withdraw/confirm", dependencies=[Depends(verify_csrf)])
def withdraw_confirm(request: Request, amount: str = Form(""), request_key: str = Form(""),
                     user: dict = Depends(require_customer), conn=Depends(get_conn)):
    """Step 2 of 2: the money moves. sp_transfer charges the fee itself."""
    context = withdraw_context(conn, user, request_key, amount)
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:          # the hidden field was edited: start again
        return render(request, "withdraw.html", {**context, "amount_error": str(err)},
                      status_code=400)
    # "To your bank" is the SYSTEM account; the wallet comes from the session
    return run_transfer(request, conn, "withdraw.html", context, request_key,
                        user["account_id"], request.app.state.house["SYSTEM"], value)


# -- send --------------------------------------------------------------------------

ACCOUNT_NO_RE = re.compile(r"[0-9]{10}")
NOTE_MAX = 140                      # transfers.note is VARCHAR(140)


def cooling_policy(conn) -> tuple:
    """(cap in rupees, hours): what a new payee can receive, and for how long."""
    values = {row["policy_code"]: row["policy_value"] for row in fetch_all(
        conn,
        "SELECT policy_code, policy_value FROM policies WHERE policy_code IN (%s, %s)",
        ("NEW_PAYEE_COOLING_CAP", "NEW_PAYEE_COOLING_HOURS"))}
    return values["NEW_PAYEE_COOLING_CAP"], int(values["NEW_PAYEE_COOLING_HOURS"])


def saved_payees(conn, user_id, cooling_hours) -> list[dict]:
    """The user's payees. is_new: saved within the cooling period (the cap's
    clock may have started earlier, at a first payment, which only shortens it)."""
    return fetch_all(
        conn,
        "SELECT p.payee_account_id, p.nickname, p.added_at, a.account_no, a.status, "
        "       u.full_name, p.added_at > NOW(6) - INTERVAL %s HOUR AS is_new "
        "FROM payees p "
        "JOIN accounts a ON a.account_id = p.payee_account_id "
        "JOIN users u ON u.user_id = a.user_id "
        "WHERE p.user_id = %s "
        "ORDER BY p.nickname",
        (cooling_hours, user_id))


def find_wallet(conn, account_no, own_account_id, own_message):
    """A wallet number typed in a form -> (account_id, None), or (None, (field
    error, HTTP status)). Only translates the number: frozen, limits, the cap
    and funds are checked again inside sp_transfer, under the row lock, so a
    change between this read and the CALL can't slip by. account_type =
    'WALLET' keeps the house accounts out of reach."""
    account_no = account_no.replace(" ", "")          # people type '619 482 7305'
    if not ACCOUNT_NO_RE.fullmatch(account_no):
        return None, ("Enter the 10-digit wallet number.", 400)
    wallet = fetch_one(conn,
                       "SELECT account_id FROM accounts WHERE account_no = %s AND account_type = 'WALLET'",
                       (account_no,))
    if wallet is None:
        return None, ("No wallet has that account number.", 404)
    if wallet["account_id"] == own_account_id:
        return None, (own_message, 400)
    return wallet["account_id"], None


def send_context(conn, user, request_key, account_no="", amount="", note="", payee_no=""):
    cap, hours = cooling_policy(conn)
    return {"request_key": request_key, "account_no": account_no, "amount": amount,
            "note": note, "payee_no": payee_no,
            "limits": effective_limits(conn, user["account_id"]),
            "payees": saved_payees(conn, user["user_id"], hours),
            "cooling_cap": cap, "cooling_hours": hours}


@router.get("/send")
def send_form(request: Request, to: str = "", user: dict = Depends(require_customer),
              conn=Depends(get_conn)):
    # ?to= comes from the Pay link on the payees page; it only fills in the form
    return render(request, "send.html", send_context(conn, user, new_request_key(), account_no=to))


@router.post("/send", dependencies=[Depends(verify_csrf)])
def send(request: Request, account_no: str = Form(""), payee_no: str = Form(""),
         amount: str = Form(""), note: str = Form(""), request_key: str = Form(""),
         user: dict = Depends(require_customer), conn=Depends(get_conn)):
    account_no, payee_no, note = account_no.replace(" ", ""), payee_no.strip(), note.strip()
    context = send_context(conn, user, request_key, account_no, amount, note, payee_no)

    errors, status = {}, 400
    if account_no and payee_no and account_no != payee_no:
        errors["account_no"] = "Choose a saved payee or type a number, not both."
    else:
        receiver_id, problem = find_wallet(conn, account_no or payee_no, user["account_id"],
                                           "You can't send money to your own wallet.")
        if problem:
            errors["account_no"], status = problem
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:
        errors["amount"] = str(err)
    if len(note) > NOTE_MAX:
        errors["note"] = f"Keep the note to {NOTE_MAX} characters."
    if errors:
        return render(request, "send.html", {**context, "errors": errors}, status_code=status)

    return run_transfer(request, conn, "send.html", context, request_key,
                        user["account_id"], receiver_id, value, note or None)


# -- payees ------------------------------------------------------------------------

NICKNAME_MAX = 50                   # payees.nickname is VARCHAR(50)
PAYEE_DUPLICATES = {                # which unique key a 1062 names -> the field to blame
    "PRIMARY": ("account_no", "You have already saved this wallet."),
    "uq_payees_nickname": ("nickname", "You already use this nickname for another payee."),
}


def payees_page(request, conn, user, status_code=200, **context):
    cap, hours = cooling_policy(conn)
    return render(request, "payees.html",
                  {"payees": saved_payees(conn, user["user_id"], hours),
                   "cooling_cap": cap, "cooling_hours": hours, "errors": {}, **context},
                  status_code=status_code)


@router.get("/payees")
def payees(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return payees_page(request, conn, user)


@router.post("/payees", dependencies=[Depends(verify_csrf)])
def add_payee(request: Request, account_no: str = Form(""), nickname: str = Form(""),
              user: dict = Depends(require_customer), conn=Depends(get_conn)):
    nickname = nickname.strip()
    form = {"account_no": account_no, "nickname": nickname}
    errors, status = {}, 400
    payee_id, problem = find_wallet(conn, account_no, user["account_id"],
                                    "You can't save your own wallet as a payee.")
    if problem:
        errors["account_no"], status = problem
    if not 1 <= len(nickname) <= NICKNAME_MAX:
        errors["nickname"] = f"Give a nickname of at most {NICKNAME_MAX} characters."
    if errors:
        return payees_page(request, conn, user, status, form=form, errors=errors)

    # added_at is left to the database: the app login has no right to write it,
    # so nobody can backdate a payee to get past the new-payee cap.
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO payees (user_id, payee_account_id, nickname) VALUES (%s, %s, %s)",
                    (user["user_id"], payee_id, nickname))
        cur.close()
    except mysql.connector.IntegrityError as err:
        duplicate = next((value for key, value in PAYEE_DUPLICATES.items() if key in err.msg), None)
        if err.errno != 1062 or duplicate is None:
            raise
        field, message = duplicate
        return payees_page(request, conn, user, 409, form=form, errors={field: message})

    cap, hours = cooling_policy(conn)
    flash(request, f"Saved {nickname}. A new payee can receive at most {inr(cap)} "
                   f"in their first {hours} hours.")
    return RedirectResponse("/payees", status_code=303)


@router.post("/payees/{payee_account_id}/delete", dependencies=[Depends(verify_csrf)])
def delete_payee(request: Request, payee_account_id: int,
                 user: dict = Depends(require_customer), conn=Depends(get_conn)):
    # The owner comes from the session, so a forged URL can only reach your own rows
    cur = conn.cursor()
    cur.execute("DELETE FROM payees WHERE user_id = %s AND payee_account_id = %s",
                (user["user_id"], payee_account_id))
    deleted = cur.rowcount
    cur.close()
    if deleted == 0:
        raise HTTPException(status_code=404)
    flash(request, "Payee removed.")
    return RedirectResponse("/payees", status_code=303)


# -- limits ------------------------------------------------------------------------

LIMIT_TYPES = {"PER_TRANSFER": "per-transfer", "DAILY": "daily"}
LIMIT_MAX = Decimal("10000000")     # ₹1 crore: a sanity bound for the form


def limits_page(request, conn, user, status_code=200, **context):
    delay = fetch_one(conn, "SELECT policy_value FROM policies WHERE policy_code = %s",
                      ("LIMIT_RAISE_DELAY_HOURS",))["policy_value"]
    return render(request, "limits.html",
                  {"limits": effective_limits(conn, user["account_id"]),
                   "delay_hours": int(delay), "errors": {}, "form": {}, **context},
                  status_code=status_code)


@router.get("/limits")
def limits(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return limits_page(request, conn, user)


@router.post("/limits", dependencies=[Depends(verify_csrf)])
def set_limit(request: Request, limit_type: str = Form(""), amount: str = Form(""),
              user: dict = Depends(require_customer), conn=Depends(get_conn)):
    form = {"limit_type": limit_type, "amount": amount}
    errors = {}
    if limit_type not in LIMIT_TYPES:
        errors["limit_type"] = "Choose the per-transfer or the daily limit."
    try:
        value = parse_amount(amount, LIMIT_MAX, f"A limit can be at most {inr(LIMIT_MAX)}.")
    except ValueError as err:
        errors["amount"] = str(err)
    if errors:
        return limits_page(request, conn, user, 400, form=form, errors=errors)

    # Rule 4: limits change only through sp_set_limit, which also decides
    # whether the change applies now (lower) or after the delay (raise).
    try:
        effective_from, pending = call_set_limit(conn, user["account_id"], user["user_id"],
                                                 limit_type, value)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        return limits_page(request, conn, user, status, form=form, error=message)

    name = LIMIT_TYPES[limit_type]
    if pending:
        flash(request, f"Your {name} limit will rise to {inr(value)} on {when(effective_from)}. "
                       f"Until then your current limit stays in force.")
    else:
        flash(request, f"Your {name} limit is now {inr(value)}.")
    return RedirectResponse("/limits", status_code=303)


# -- freeze ------------------------------------------------------------------------

def wallet_status(conn, account_id) -> str:
    return fetch_one(conn, "SELECT status FROM accounts WHERE account_id = %s",
                     (account_id,))["status"]


@router.get("/freeze")
def freeze_form(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return render(request, "freeze.html", {"status": wallet_status(conn, user["account_id"])})


@router.post("/freeze", dependencies=[Depends(verify_csrf)])
def freeze(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    # Rule 4: freezing only through sp_freeze_wallet. It checks that the actor
    # is the owner (or staff), and its audit row names the customer.
    call_procedure(conn, "CALL sp_freeze_wallet(%s, %s)", (user["account_id"], user["user_id"]))
    flash(request, "Your wallet is frozen. No money can go in or out until support unfreezes it.")
    return RedirectResponse("/dashboard", status_code=303)


# -- statement ---------------------------------------------------------------------

STATEMENT_DAYS = 30
CSV_COLUMNS = ["transfer_id", "created_at", "transfer_type", "entry_side",
               "counterparty_account_no", "counterparty_name", "note", "fee",
               "reverses_transfer_id", "amount", "running_balance"]


def csv_safe(value):
    """Text another person typed (a note, a name) could start with = + - or @
    and run as a formula when the CSV is opened in Excel. A leading ' makes it text."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def statement_csv(rows, account_no, date_from, date_to) -> Response:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        # Money stays exact: str(Decimal) is '1005.00', never a float
        writer.writerow([csv_safe(row[column]) if column in ("note", "counterparty_name")
                         else ("" if row[column] is None else row[column])
                         for column in CSV_COLUMNS])
    filename = f"statement-{account_no}-{date_from}-to-{date_to}.csv"
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/statement")
def statement(request: Request, date_from: str = Query("", alias="from"),
              date_to: str = Query("", alias="to"), format: str = "html",
              user: dict = Depends(require_customer), conn=Depends(get_conn)):
    # Dates come from the MySQL server's clock, like the timestamps they filter
    today = fetch_one(conn, "SELECT CURDATE() AS today")["today"]
    error = None
    try:
        start = date.fromisoformat(date_from) if date_from else today - timedelta(days=STATEMENT_DAYS)
        end = date.fromisoformat(date_to) if date_to else today
        if start > end:
            error = "The start date must be on or before the end date."
    except ValueError:
        error, start, end = "Enter dates as YYYY-MM-DD.", today - timedelta(days=STATEMENT_DAYS), today
    account = fetch_one(conn, "SELECT account_no, balance FROM accounts WHERE account_id = %s",
                        (user["account_id"],))
    if error:
        return render(request, "statement.html",
                      {"rows": [], "date_from": date_from, "date_to": date_to,
                       "account": account, "error": error}, status_code=400)

    # The running balance is the procedure's window function, not Python's sum
    rows = call_procedure(conn, "CALL sp_account_statement(%s, %s, %s)",
                          (user["account_id"], start, end))
    if format == "csv":
        return statement_csv(rows, account["account_no"], start, end)
    opening = rows[0]["running_balance"] - rows[0]["amount"] if rows else None
    return render(request, "statement.html",
                  {"rows": rows, "date_from": start.isoformat(), "date_to": end.isoformat(),
                   "account": account, "opening": opening,
                   "closing": rows[-1]["running_balance"] if rows else None})


# -- receipt -----------------------------------------------------------------------

@router.get("/transfers/{transfer_id}")
def receipt(request: Request, transfer_id: int, user: dict = Depends(require_customer),
            conn=Depends(get_conn)):
    account_id = user["account_id"]
    # Only a transfer with this wallet on one side. Someone else's gets the
    # same 404 as a missing one, so receipt ids can't be probed.
    transfer = fetch_one(conn,
                         "SELECT * FROM v_transfer_details "
                         "WHERE transfer_id = %s AND %s IN (from_account_id, to_account_id)",
                         (transfer_id, account_id))
    if transfer is None:
        raise HTTPException(status_code=404)
    reversed_by = fetch_one(conn, "SELECT transfer_id FROM transfers WHERE reverses_transfer_id = %s",
                            (transfer_id,))
    return render(request, "receipt.html", {
        "t": transfer,
        "sent": transfer["from_account_id"] == account_id,
        "reversed_by": reversed_by["transfer_id"] if reversed_by else None,
    })
