"""Staff pages for fraud work: the alert queue and review, wallets, transfers
and freezing. The router-level guard runs require_staff for every route in
this file, so a new route can't forget it. The acting analyst always comes
from the session, never from a form."""
import re
from decimal import Decimal

import mysql.connector
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.db import (call_procedure, call_request_change, effective_limits, fetch_all, fetch_one,
                    get_conn, recent_entries, user_message, wallet_funds)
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
    """Can a reversal of this transfer be requested? Only a completed
    wallet-to-wallet payment (one on hold or rejected moved no money), not yet
    reversed, with no reversal already waiting. The page only hides the
    button: sp_request_change checks all of it again (5045)."""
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
                                     and transfer["status"] == "COMPLETED"
                                     and reversed_by is None and pending is None)}


def transfer_status(conn, alert_id):
    """COMPLETED, HELD or REJECTED for the transfer an alert is on (None if no such alert)."""
    row = fetch_one(conn,
                    "SELECT d.status FROM fraud_alerts a "
                    "JOIN v_transfer_details d ON d.transfer_id = a.transfer_id "
                    "WHERE a.alert_id = %s",
                    (alert_id,))
    return row["status"] if row else None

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
        "       d.transfer_id, d.transfer_type, d.amount, d.from_name, d.from_account_no, d.to_name, "
        "       d.status AS transfer_status "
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
    sender["on_hold"] = wallet_funds(conn, sender_id)["on_hold"]
    # A false alarm releases a held payment only when it clears its last open alert
    open_alerts = fetch_one(conn,
                            "SELECT COUNT(*) AS n FROM fraud_alerts "
                            "WHERE transfer_id = %s AND status = 'OPEN'",
                            (alert["transfer_id"],))["n"]
    return render(request, "analyst/alert.html",
                  {"alert": alert, "t": transfer, "sender": sender,
                   "releases": transfer["status"] == "HELD" and open_alerts == 1,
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
    # the same transaction; the audit rows name the reviewer. For a payment on
    # hold, the procedure also rejects or releases it (5024 if a wallet is frozen).
    was_held = transfer_status(conn, alert_id) == "HELD"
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
        flash(request, "Confirmed as fraud. The payment is stopped and the sender's wallet is now frozen."
              if was_held else "Confirmed as fraud. The sender's wallet is now frozen.")
    elif was_held and transfer_status(conn, alert_id) == "COMPLETED":
        flash(request, "Marked as a false alarm. The payment is released: the money has moved.")
    elif was_held:
        flash(request, "Marked as a false alarm. The payment stays on hold until its other alerts "
                       "are reviewed.")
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
                  {"account": account, "held": wallet_funds(conn, account_id)["held"],
                   "limits": effective_limits(conn, account_id),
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


# -- fraud rules -------------------------------------------------------------------

# The settings each rule's SQL actually reads (see sp_evaluate_fraud_rules and
# chk_rules_params); severity and is_active apply to every rule.
RULE_FIELDS = {
    "VELOCITY": ("count_threshold", "window_minutes"),
    "AMOUNT_SPIKE": ("amount_threshold", "count_threshold", "window_minutes", "factor"),
    "NEW_PAYEE_LARGE": ("amount_threshold",),
    "BALANCE_DRAIN": ("amount_threshold", "factor"),
    "REPEATED_ALERTS": ("count_threshold", "window_minutes"),
}
COMMON_FIELDS = ("severity", "is_active")
FIELD_LABELS = {"severity": "Severity", "is_active": "Active",
                "amount_threshold": "Amount threshold (₹)", "count_threshold": "Count threshold",
                "window_minutes": "Window (minutes)", "factor": "Factor"}
WHOLE_RE = re.compile(r"[0-9]+")
DECIMAL_RE = re.compile(r"[0-9]+(\.[0-9]{1,2})?")
MAX_WINDOW_MINUTES = 525_600        # a year: a sanity bound, not a database rule


def check_rule_value(rule_code, field, value) -> str | None:
    """None if `value` is a sensible new `field` for this rule, else a message.
    sp_request_change only checks the shape (digits, LOW/MEDIUM/HIGH); the
    CHECK constraints (count >= 1, a drain factor <= 1, ...) would only fail
    when the change is approved, in the checker's face. So check meaning here."""
    if field not in COMMON_FIELDS + RULE_FIELDS[rule_code]:
        return "This rule doesn't use that setting."
    if field == "severity":
        return None if value in ("LOW", "MEDIUM", "HIGH") else "Choose LOW, MEDIUM or HIGH."
    if field == "is_active":
        return None if value in ("0", "1") else "Choose on or off."
    if field in ("count_threshold", "window_minutes"):
        top = MAX_WINDOW_MINUTES if field == "window_minutes" else 1_000_000
        if not WHOLE_RE.fullmatch(value) or not 1 <= int(value) <= top:
            return f"Enter a whole number from 1 to {top:,}."
        return None
    if not DECIMAL_RE.fullmatch(value):
        return "Enter a number with at most 2 decimals."
    number = Decimal(value)
    if field == "amount_threshold" and number > Decimal("999999999999.99"):
        return "That amount is too large."
    if field == "factor":
        top = Decimal("1") if rule_code == "BALANCE_DRAIN" else Decimal("9999.99")
        if not 0 < number <= top:
            return f"Enter a factor above 0 and at most {top}."
    return None


def rules_page(request, conn, status_code=200, **context):
    rules = fetch_all(conn, "SELECT * FROM fraud_rules ORDER BY rule_id")
    pending = fetch_all(conn,
                        "SELECT r.approval_id, r.target_id, r.field_name, r.new_value, r.requested_at, "
                        "       u.full_name AS requested_by_name "
                        "FROM approval_requests r JOIN users u ON u.user_id = r.requested_by "
                        "WHERE r.change_type = 'UPDATE_RULE' AND r.status = 'PENDING' "
                        "ORDER BY r.approval_id")
    for rule in rules:
        rule["fields"] = COMMON_FIELDS + RULE_FIELDS[rule["rule_code"]]
        rule["pending"] = [p for p in pending if p["target_id"] == rule["rule_id"]]
    return render(request, "analyst/rules.html",
                  {"rules": rules, "labels": FIELD_LABELS, "form": {}, "errors": {}, **context},
                  status_code=status_code)


@router.get("/rules")
def rules(request: Request, conn=Depends(get_conn)):
    return rules_page(request, conn)


@router.post("/rules", dependencies=[Depends(verify_csrf)])
def request_rule_change(request: Request, rule_id: int = Form(0), field: str = Form(""),
                        new_value: str = Form(""), reason: str = Form(""),
                        user: dict = Depends(require_staff), conn=Depends(get_conn)):
    """A threshold change becomes an UPDATE_RULE request: one field per
    request, applied only when a second analyst or admin approves it."""
    rule = fetch_one(conn, "SELECT rule_id, rule_code FROM fraud_rules WHERE rule_id = %s", (rule_id,))
    if rule is None:
        raise HTTPException(status_code=404)
    new_value, reason = new_value.strip(), reason.strip()
    form = {"rule_id": rule_id, "field": field, "new_value": new_value, "reason": reason}
    errors = {}
    problem = check_rule_value(rule["rule_code"], field, new_value)
    if problem:
        errors["new_value"] = problem
    if not 1 <= len(reason) <= 255:
        errors["reason"] = "Give a reason (at most 255 characters)."
    if errors:
        return rules_page(request, conn, 400, form=form, errors=errors)

    try:
        approval_id = call_request_change(conn, user["user_id"], "UPDATE_RULE", rule_id,
                                          field, new_value, reason)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        return rules_page(request, conn, status, form=form, errors={"new_value": message})
    flash(request, f"Request #{approval_id} filed. A different analyst or admin must approve it.")
    return RedirectResponse("/analyst/rules", status_code=303)


# -- ledger health check -------------------------------------------------------------

@router.get("/ledger-check")
def ledger_check(request: Request, conn=Depends(get_conn)):
    """sp_verify_ledger: entries sum to zero, transfers match their lines,
    cached balances match the ledger, reversals mirror their payments, and
    every wallet still holds the money its payments on hold reserve."""
    checks = call_procedure(conn, "CALL sp_verify_ledger()")
    # The procedure is a UNION ALL: the first row measures rupees (a SUM), the
    # rest count rows. A UNION column has one type, so MySQL widens the counts
    # to DECIMAL too (1 comes back as 1.00). Show each as what it is.
    for position, check in enumerate(checks):
        check["is_rupees"] = position == 0
    return render(request, "analyst/ledger_check.html",
                  {"checks": checks, "all_pass": all(c["result"] == "PASS" for c in checks)})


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
