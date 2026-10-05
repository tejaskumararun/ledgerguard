"""Staff pages for fraud work: the alert queue and review, wallets, transfers
and freezing. The router-level guard runs require_staff for every route in
this file, so a new route can't forget it. The acting analyst always comes
from the session, never from a form."""
import mysql.connector
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.db import (call_procedure, effective_limits, fetch_all, fetch_one, get_conn,
                    recent_entries, user_message)
from app.security import require_staff, safe_back, verify_csrf
from app.templating import flash, render

router = APIRouter(prefix="/analyst", dependencies=[Depends(require_staff)])

ALERT_STATUSES = ("OPEN", "CONFIRMED_FRAUD", "FALSE_ALARM")
REVIEW_NOTE_MAX = 255               # fraud_alerts.review_note is VARCHAR(255)


# -- shared reads ------------------------------------------------------------------

def wallet_alerts(conn, account_id, exclude_alert_id=0) -> list[dict]:
    """Alerts raised on transfers sent from this wallet, newest first."""
    return fetch_all(
        conn,
        "SELECT a.alert_id, a.severity, a.status, a.details, a.created_at, r.rule_name "
        "FROM fraud_alerts a "
        "JOIN fraud_rules r ON r.rule_id = a.rule_id "
        "JOIN transfers t ON t.transfer_id = a.transfer_id "
        "WHERE t.from_account_id = %s AND a.alert_id <> %s "
        "ORDER BY a.alert_id DESC",
        (account_id, exclude_alert_id))


def reversal_state(conn, transfer) -> dict:
    """Can a reversal of this transfer be requested? Only a wallet-to-wallet
    payment, not yet reversed, with no reversal already waiting. The page only
    hides the button: sp_request_change checks all of it again (5045)."""
    reversed_by = fetch_one(conn, "SELECT transfer_id FROM transfers WHERE reverses_transfer_id = %s",
                            (transfer["transfer_id"],))
    pending = fetch_one(conn,
                        "SELECT r.approval_id, u.full_name AS requested_by_name "
                        "FROM approval_requests r JOIN users u ON u.user_id = r.requested_by "
                        "WHERE r.change_type = 'REVERSE_TRANSFER' AND r.target_id = %s "
                        "  AND r.status = 'PENDING'",
                        (transfer["transfer_id"],))
    return {"reversed_by": reversed_by["transfer_id"] if reversed_by else None,
            "pending_reversal": pending,
            "can_request_reversal": (transfer["transfer_type"] == "PAYMENT"
                                     and reversed_by is None and pending is None)}


# -- the queue ---------------------------------------------------------------------

@router.get("/alerts")
def alerts(request: Request, status: str = "", rule: str = "", conn=Depends(get_conn)):
    rules = fetch_all(conn, "SELECT rule_code, rule_name FROM fraud_rules ORDER BY rule_id")
    # Unknown filter values are dropped rather than passed on
    status = status if status in ALERT_STATUSES else ""
    rule = rule if rule in {r["rule_code"] for r in rules} else ""
    # The SQL text never changes: an empty filter makes its condition true.
    # Order: open alerts first, then HIGH before MEDIUM before LOW, oldest first.
    rows = fetch_all(
        conn,
        "SELECT a.alert_id, a.severity, a.status, a.details, a.created_at, "
        "       r.rule_code, r.rule_name, "
        "       d.transfer_id, d.transfer_type, d.amount, d.from_name, d.from_account_no, d.to_name "
        "FROM fraud_alerts a "
        "JOIN fraud_rules r ON r.rule_id = a.rule_id "
        "JOIN v_transfer_details d ON d.transfer_id = a.transfer_id "
        "WHERE (%s = '' OR a.status = %s) AND (%s = '' OR r.rule_code = %s) "
        "ORDER BY a.status = 'OPEN' DESC, FIELD(a.severity, 'HIGH', 'MEDIUM', 'LOW'), "
        "         a.created_at, a.alert_id "
        "LIMIT 200",
        (status, status, rule, rule))
    return render(request, "analyst/alerts.html",
                  {"alerts": rows, "rules": rules, "statuses": ALERT_STATUSES,
                   "status": status, "rule": rule})


# -- one alert -----------------------------------------------------------------------

def alert_page(request, conn, alert_id, status_code=200, **context):
    alert = fetch_one(
        conn,
        "SELECT a.*, r.rule_code, r.rule_name, r.description AS rule_description, "
        "       rv.full_name AS reviewer_name "
        "FROM fraud_alerts a "
        "JOIN fraud_rules r ON r.rule_id = a.rule_id "
        "LEFT JOIN users rv ON rv.user_id = a.reviewed_by "
        "WHERE a.alert_id = %s",
        (alert_id,))
    if alert is None:
        raise HTTPException(status_code=404)
    transfer = fetch_one(conn, "SELECT * FROM v_transfer_details WHERE transfer_id = %s",
                         (alert["transfer_id"],))
    # Rules only check money leaving a wallet, so the sender is always a wallet
    sender_id = transfer["from_account_id"]
    sender = fetch_one(conn,
                       "SELECT a.account_id, a.account_no, a.status, a.balance, u.full_name "
                       "FROM accounts a JOIN users u ON u.user_id = a.user_id "
                       "WHERE a.account_id = %s",
                       (sender_id,))
    return render(request, "analyst/alert.html",
                  {"alert": alert, "t": transfer, "sender": sender,
                   "entries": recent_entries(conn, sender_id),
                   "other_alerts": wallet_alerts(conn, sender_id, alert_id),
                   "form": {}, **reversal_state(conn, transfer), **context},
                  status_code=status_code)


@router.get("/alerts/{alert_id}")
def alert_detail(request: Request, alert_id: int, conn=Depends(get_conn)):
    return alert_page(request, conn, alert_id)


@router.post("/alerts/{alert_id}/review", dependencies=[Depends(verify_csrf)])
def review_alert(request: Request, alert_id: int, decision: str = Form(""), note: str = Form(""),
                 user: dict = Depends(require_staff), conn=Depends(get_conn)):
    note = note.strip()
    form = {"decision": decision, "note": note}
    if len(note) > REVIEW_NOTE_MAX:
        return alert_page(request, conn, alert_id, 400, form=form,
                          error=f"Keep the note to {REVIEW_NOTE_MAX} characters.")
    # The decision goes to the procedure as typed: it refuses anything but
    # CONFIRMED_FRAUD or FALSE_ALARM (5023). Confirming freezes the sender in
    # the same transaction; the audit rows name the reviewer.
    try:
        call_procedure(conn, "CALL sp_review_alert(%s, %s, %s, %s)",
                       (alert_id, user["user_id"], decision, note or None))
    except mysql.connector.Error as err:
        if err.errno == 5020:
            raise HTTPException(status_code=404)
        message, status = user_message(err)
        if status >= 500:
            raise
        return alert_page(request, conn, alert_id, status, form=form, error=message)

    if decision == "CONFIRMED_FRAUD":
        flash(request, "Confirmed as fraud. The sender's wallet is now frozen.")
    else:
        flash(request, "Marked as a false alarm.")
    return RedirectResponse(f"/analyst/alerts/{alert_id}", status_code=303)


# -- wallets -----------------------------------------------------------------------

@router.get("/accounts/{account_id}")
def wallet(request: Request, account_id: int, conn=Depends(get_conn)):
    account = fetch_one(conn,
                        "SELECT a.account_id, a.account_no, a.status, a.balance, a.created_at, "
                        "       u.user_id, u.full_name, u.email, u.phone, u.is_active "
                        "FROM accounts a JOIN users u ON u.user_id = a.user_id "
                        "WHERE a.account_id = %s AND a.account_type = 'WALLET'",
                        (account_id,))
    if account is None:                     # the house accounts are not wallets
        raise HTTPException(status_code=404)
    pending_unfreeze = fetch_all(conn,
                                 "SELECT r.approval_id, r.requested_at, u.full_name AS requested_by_name "
                                 "FROM approval_requests r JOIN users u ON u.user_id = r.requested_by "
                                 "WHERE r.change_type = 'UNFREEZE_WALLET' AND r.target_id = %s "
                                 "  AND r.status = 'PENDING'",
                                 (account_id,))
    return render(request, "analyst/wallet.html",
                  {"account": account, "limits": effective_limits(conn, account_id),
                   "entries": recent_entries(conn, account_id),
                   "alerts": wallet_alerts(conn, account_id),
                   "pending_unfreeze": pending_unfreeze})


@router.post("/accounts/{account_id}/freeze", dependencies=[Depends(verify_csrf)])
def freeze_wallet(request: Request, account_id: int, back: str = Form(""),
                  user: dict = Depends(require_staff), conn=Depends(get_conn)):
    # Freezing needs one person and applies at once (rule 4: only through
    # sp_freeze_wallet). Unfreezing needs a second person: see /requests.
    try:
        call_procedure(conn, "CALL sp_freeze_wallet(%s, %s)", (account_id, user["user_id"]))
    except mysql.connector.Error as err:
        if err.errno == 5003:
            raise HTTPException(status_code=404)
        raise
    flash(request, "Wallet frozen. Unfreezing it will need a second person's approval.")
    return RedirectResponse(safe_back(back, f"/analyst/accounts/{account_id}"), status_code=303)


# -- transfers ---------------------------------------------------------------------

@router.get("/transfers/{transfer_id}")
def transfer_detail(request: Request, transfer_id: int, conn=Depends(get_conn)):
    """Any transfer, for staff. The customer receipt only shows a customer's own."""
    transfer = fetch_one(conn, "SELECT * FROM v_transfer_details WHERE transfer_id = %s",
                         (transfer_id,))
    if transfer is None:
        raise HTTPException(status_code=404)
    alerts = fetch_all(conn,
                       "SELECT a.alert_id, a.severity, a.status, a.details, r.rule_name "
                       "FROM fraud_alerts a JOIN fraud_rules r ON r.rule_id = a.rule_id "
                       "WHERE a.transfer_id = %s ORDER BY a.alert_id",
                       (transfer_id,))
    return render(request, "analyst/transfer.html",
                  {"t": transfer, "alerts": alerts, **reversal_state(conn, transfer)})
