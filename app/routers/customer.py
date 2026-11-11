import re
import uuid
from datetime import date, timedelta

import mysql.connector
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from app.db import (call_procedure, call_transfer, execute, fetch_all, fetch_one, get_conn,
                    limits, recent_entries, user_message)
from app.formatting import inr, parse_amount
from app.security import require_customer
from app.templating import flash, render

router = APIRouter()

ACCOUNT_NO_RE = re.compile(r"[0-9]{10}")


def new_key() -> str:
    return uuid.uuid4().hex


def get_account(conn, account_id) -> dict:
    return fetch_one(conn, "SELECT account_no, status, balance FROM accounts WHERE account_id = %s",
                     (account_id,))


def do_transfer(request, conn, template, context, request_key, from_id, to_id, amount, note=None):
    # money only moves through sp_transfer; its errors are shown on the form
    try:
        transfer_id = call_transfer(conn, request_key, from_id, to_id, amount, note)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        return render(request, template, {**context, "error": message}, status_code=status)
    return RedirectResponse(f"/transfers/{transfer_id}", status_code=303)


def find_wallet(conn, account_no):
    account_no = account_no.replace(" ", "")
    if not ACCOUNT_NO_RE.fullmatch(account_no):
        return None, "Enter the 10-digit wallet number."
    row = fetch_one(conn, "SELECT account_id FROM accounts WHERE account_no = %s "
                          "AND account_type = 'WALLET'", (account_no,))
    if row is None:
        return None, "No wallet has that account number."
    return row["account_id"], None


@router.get("/dashboard")
def dashboard(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    account_id = user["account_id"]
    return render(request, "dashboard.html",
                  {"account": get_account(conn, account_id),
                   "limits": limits(conn, account_id),
                   "entries": recent_entries(conn, account_id)})


@router.get("/deposit")
def deposit_form(request: Request, user: dict = Depends(require_customer)):
    return render(request, "deposit.html", {"request_key": new_key()})


@router.post("/deposit")
def deposit(request: Request, amount: str = Form(""), request_key: str = Form(""),
            user: dict = Depends(require_customer), conn=Depends(get_conn)):
    context = {"request_key": request_key, "amount": amount}
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:
        return render(request, "deposit.html", {**context, "amount_error": str(err)}, status_code=400)
    # deposits come from the SYSTEM account (the outside bank)
    return do_transfer(request, conn, "deposit.html", context, request_key,
                       request.app.state.house["SYSTEM"], user["account_id"], value)


@router.get("/withdraw")
def withdraw_form(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return render(request, "withdraw.html",
                  {"request_key": new_key(), "account": get_account(conn, user["account_id"])})


@router.post("/withdraw")
def withdraw(request: Request, amount: str = Form(""), request_key: str = Form(""),
             user: dict = Depends(require_customer), conn=Depends(get_conn)):
    context = {"request_key": request_key, "amount": amount,
               "account": get_account(conn, user["account_id"])}
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:
        return render(request, "withdraw.html", {**context, "amount_error": str(err)}, status_code=400)
    return do_transfer(request, conn, "withdraw.html", context, request_key,
                       user["account_id"], request.app.state.house["SYSTEM"], value)


def get_payees(conn, user_id):
    return fetch_all(
        conn,
        "SELECT p.payee_account_id, p.nickname, a.account_no, a.status, u.full_name "
        "FROM payees p "
        "JOIN accounts a ON a.account_id = p.payee_account_id "
        "JOIN users u ON u.user_id = a.user_id "
        "WHERE p.user_id = %s ORDER BY p.nickname",
        (user_id,))


@router.get("/send")
def send_form(request: Request, to: str = "", user: dict = Depends(require_customer),
              conn=Depends(get_conn)):
    return render(request, "send.html",
                  {"request_key": new_key(), "account_no": to, "errors": {},
                   "limits": limits(conn, user["account_id"]),
                   "payees": get_payees(conn, user["user_id"])})


@router.post("/send")
def send(request: Request, account_no: str = Form(""), payee_no: str = Form(""),
         amount: str = Form(""), note: str = Form(""), request_key: str = Form(""),
         user: dict = Depends(require_customer), conn=Depends(get_conn)):
    note = note.strip()
    context = {"request_key": request_key, "account_no": account_no, "payee_no": payee_no,
               "amount": amount, "note": note,
               "limits": limits(conn, user["account_id"]),
               "payees": get_payees(conn, user["user_id"])}
    errors = {}
    to_id, problem = find_wallet(conn, account_no or payee_no)
    if problem:
        errors["account_no"] = problem
    try:
        value = parse_amount(amount, request.app.state.settings.max_transfer)
    except ValueError as err:
        errors["amount"] = str(err)
    if errors:
        return render(request, "send.html", {**context, "errors": errors}, status_code=400)
    return do_transfer(request, conn, "send.html", {**context, "errors": {}}, request_key,
                       user["account_id"], to_id, value, note or None)


@router.get("/payees")
def payees(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return render(request, "payees.html",
                  {"payees": get_payees(conn, user["user_id"]), "form": {}, "errors": {}})


@router.post("/payees")
def add_payee(request: Request, account_no: str = Form(""), nickname: str = Form(""),
              user: dict = Depends(require_customer), conn=Depends(get_conn)):
    nickname = nickname.strip()
    form = {"account_no": account_no, "nickname": nickname}
    errors = {}
    payee_id, problem = find_wallet(conn, account_no)
    if problem:
        errors["account_no"] = problem
    elif payee_id == user["account_id"]:
        errors["account_no"] = "You can't save your own wallet."
    if not 1 <= len(nickname) <= 50:
        errors["nickname"] = "Give a nickname of at most 50 characters."
    if not errors:
        try:
            execute(conn, "INSERT INTO payees (user_id, payee_account_id, nickname) VALUES (%s, %s, %s)",
                    (user["user_id"], payee_id, nickname))
            flash(request, f"Saved {nickname}.")
            return RedirectResponse("/payees", status_code=303)
        except mysql.connector.IntegrityError:
            errors["account_no"] = "This wallet or nickname is already saved."
    return render(request, "payees.html",
                  {"payees": get_payees(conn, user["user_id"]), "form": form, "errors": errors},
                  status_code=400)


@router.post("/payees/{payee_account_id}/delete")
def delete_payee(request: Request, payee_account_id: int,
                 user: dict = Depends(require_customer), conn=Depends(get_conn)):
    execute(conn, "DELETE FROM payees WHERE user_id = %s AND payee_account_id = %s",
            (user["user_id"], payee_account_id))
    flash(request, "Payee removed.")
    return RedirectResponse("/payees", status_code=303)


@router.get("/limits")
def limits_page(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return render(request, "limits.html", {"limits": limits(conn, user["account_id"]), "form": {}})


@router.post("/limits")
def set_limit(request: Request, limit_type: str = Form(""), amount: str = Form(""),
              user: dict = Depends(require_customer), conn=Depends(get_conn)):
    form = {"limit_type": limit_type, "amount": amount}
    try:
        if limit_type not in ("PER_TRANSFER", "DAILY"):
            raise ValueError("Choose the per-transfer or the daily limit.")
        value = parse_amount(amount, request.app.state.settings.max_transfer * 10)
    except ValueError as err:
        return render(request, "limits.html",
                      {"limits": limits(conn, user["account_id"]), "form": form, "error": str(err)},
                      status_code=400)
    execute(conn,
            "INSERT INTO wallet_limits (account_id, limit_type, current_amount) VALUES (%s, %s, %s) "
            "ON DUPLICATE KEY UPDATE current_amount = VALUES(current_amount)",
            (user["account_id"], limit_type, value))
    flash(request, f"Limit changed to {inr(value)}.")
    return RedirectResponse("/limits", status_code=303)


@router.get("/freeze")
def freeze_form(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    return render(request, "freeze.html", {"account": get_account(conn, user["account_id"])})


@router.post("/freeze")
def freeze(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    execute(conn, "UPDATE accounts SET status = 'FROZEN' WHERE account_id = %s", (user["account_id"],))
    flash(request, "Your wallet is frozen. Contact support to unfreeze it.")
    return RedirectResponse("/dashboard", status_code=303)


@router.get("/statement")
def statement(request: Request, date_from: str = Query("", alias="from"),
              date_to: str = Query("", alias="to"),
              user: dict = Depends(require_customer), conn=Depends(get_conn)):
    today = date.today()
    try:
        start = date.fromisoformat(date_from) if date_from else today - timedelta(days=30)
        end = date.fromisoformat(date_to) if date_to else today
    except ValueError:
        start, end = today - timedelta(days=30), today
    rows = call_procedure(conn, "CALL sp_account_statement(%s, %s, %s)",
                          (user["account_id"], start, end))
    opening = rows[0]["running_balance"] - rows[0]["amount"] if rows else None
    closing = rows[-1]["running_balance"] if rows else None
    return render(request, "statement.html",
                  {"rows": rows, "date_from": start.isoformat(), "date_to": end.isoformat(),
                   "account": get_account(conn, user["account_id"]),
                   "opening": opening, "closing": closing})


@router.get("/transfers/{transfer_id}")
def receipt(request: Request, transfer_id: int, user: dict = Depends(require_customer),
            conn=Depends(get_conn)):
    account_id = user["account_id"]
    # only transfers this wallet is part of
    transfer = fetch_one(conn,
                         "SELECT * FROM v_transfer_details WHERE transfer_id = %s "
                         "AND (from_account_id = %s OR to_account_id = %s)",
                         (transfer_id, account_id, account_id))
    if transfer is None:
        raise HTTPException(status_code=404)
    return render(request, "receipt.html",
                  {"t": transfer, "sent": transfer["from_account_id"] == account_id})
