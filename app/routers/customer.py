"""Customer pages. The wallet is always user["account_id"], taken from the
logged-in user, never from a form or URL."""
import re
import uuid

import mysql.connector
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.db import call_transfer, fetch_all, fetch_one, get_conn, user_message
from app.formatting import parse_amount, withdrawal_fee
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


def send_context(conn, user, request_key, account_no="", amount="", note=""):
    cooling = {row["policy_code"]: row["policy_value"] for row in fetch_all(
        conn,
        "SELECT policy_code, policy_value FROM policies WHERE policy_code IN (%s, %s)",
        ("NEW_PAYEE_COOLING_CAP", "NEW_PAYEE_COOLING_HOURS"))}
    return {"request_key": request_key, "account_no": account_no, "amount": amount,
            "note": note, "limits": effective_limits(conn, user["account_id"]),
            "cooling_cap": cooling["NEW_PAYEE_COOLING_CAP"],
            "cooling_hours": int(cooling["NEW_PAYEE_COOLING_HOURS"])}


@router.get("/send")
def send_form(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return render(request, "send.html", send_context(conn, user, new_request_key()))


@router.post("/send", dependencies=[Depends(verify_csrf)])
def send(request: Request, account_no: str = Form(""), amount: str = Form(""),
         note: str = Form(""), request_key: str = Form(""),
         user: dict = Depends(require_customer), conn=Depends(get_conn)):
    account_no = account_no.replace(" ", "")          # people type '619 482 7305'
    note = note.strip()
    context = send_context(conn, user, request_key, account_no, amount, note)

    errors = {}
    if not ACCOUNT_NO_RE.fullmatch(account_no):
        errors["account_no"] = "Enter the 10-digit wallet number."
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:
        errors["amount"] = str(err)
    if len(note) > NOTE_MAX:
        errors["note"] = f"Keep the note to {NOTE_MAX} characters."
    if errors:
        return render(request, "send.html", {**context, "errors": errors}, status_code=400)

    # Only translates the number into an account_id. Frozen, limits, the
    # new-payee cap and funds are all checked again inside sp_transfer, under
    # the row lock, so a change between this read and the CALL can't slip by.
    # account_type = 'WALLET' keeps the house accounts out of reach.
    receiver = fetch_one(conn,
                         "SELECT account_id FROM accounts "
                         "WHERE account_no = %s AND account_type = 'WALLET'",
                         (account_no,))
    if receiver is None:
        return render(request, "send.html",
                      {**context, "errors": {"account_no": "No wallet has that account number."}},
                      status_code=404)
    if receiver["account_id"] == user["account_id"]:
        return render(request, "send.html",
                      {**context, "errors": {"account_no": "You can't send money to your own wallet."}},
                      status_code=400)

    return run_transfer(request, conn, "send.html", context, request_key,
                        user["account_id"], receiver["account_id"], value, note or None)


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
