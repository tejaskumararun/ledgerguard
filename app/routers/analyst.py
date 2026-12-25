import mysql.connector
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.db import (call_procedure, execute, fetch_all, fetch_one, get_conn, recent_entries,
                    user_message)
from app.security import require_staff
from app.templating import flash, render

router = APIRouter(dependencies=[Depends(require_staff)])

ALERT_STATUSES = ("OPEN", "CONFIRMED_FRAUD", "FALSE_ALARM")


@router.get("/analyst/alerts")
def alerts(request: Request, status: str = "", conn=Depends(get_conn)):
    status = status if status in ALERT_STATUSES else ""
    rows = fetch_all(
        conn,
        "SELECT a.alert_id, a.severity, a.status, a.details, a.created_at, r.rule_name, "
        "       d.transfer_id, d.amount, d.from_name, d.from_account_no "
        "FROM fraud_alerts a "
        "JOIN fraud_rules r ON r.rule_id = a.rule_id "
        "JOIN v_transfer_details d ON d.transfer_id = a.transfer_id "
        "WHERE (%s = '' OR a.status = %s) "
        "ORDER BY a.status = 'OPEN' DESC, a.created_at DESC",
        (status, status))
    return render(request, "analyst/alerts.html",
                  {"alerts": rows, "statuses": ALERT_STATUSES, "status": status})


def alert_page(request, conn, alert_id, status_code=200, error=None):
    alert = fetch_one(
        conn,
        "SELECT a.*, r.rule_name, r.description AS rule_description, rv.full_name AS reviewer_name "
        "FROM fraud_alerts a "
        "JOIN fraud_rules r ON r.rule_id = a.rule_id "
        "LEFT JOIN users rv ON rv.user_id = a.reviewed_by "
        "WHERE a.alert_id = %s",
        (alert_id,))
    if alert is None:
        raise HTTPException(status_code=404)
    transfer = fetch_one(conn, "SELECT * FROM v_transfer_details WHERE transfer_id = %s",
                         (alert["transfer_id"],))
    sender = fetch_one(conn,
                       "SELECT a.account_id, a.account_no, a.status, a.balance, u.full_name "
                       "FROM accounts a JOIN users u ON u.user_id = a.user_id "
                       "WHERE a.account_id = %s",
                       (transfer["from_account_id"],))
    return render(request, "analyst/alert.html",
                  {"alert": alert, "t": transfer, "sender": sender, "error": error,
                   "entries": recent_entries(conn, sender["account_id"])},
                  status_code=status_code)


@router.get("/analyst/alerts/{alert_id}")
def alert_detail(request: Request, alert_id: int, conn=Depends(get_conn)):
    return alert_page(request, conn, alert_id)


@router.post("/analyst/alerts/{alert_id}/review")
def review_alert(request: Request, alert_id: int, decision: str = Form(""), note: str = Form(""),
                 user: dict = Depends(require_staff), conn=Depends(get_conn)):
    try:
        call_procedure(conn, "CALL sp_review_alert(%s, %s, %s, %s)",
                       (alert_id, user["user_id"], decision, note.strip() or None))
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        return alert_page(request, conn, alert_id, status, message)
    flash(request, "Decision recorded.")
    return RedirectResponse(f"/analyst/alerts/{alert_id}", status_code=303)


@router.get("/analyst/accounts/{account_id}")
def wallet(request: Request, account_id: int, conn=Depends(get_conn)):
    account = fetch_one(conn,
                        "SELECT a.account_id, a.account_no, a.status, a.balance, "
                        "       u.full_name, u.email, u.phone "
                        "FROM accounts a JOIN users u ON u.user_id = a.user_id "
                        "WHERE a.account_id = %s",
                        (account_id,))
    if account is None:
        raise HTTPException(status_code=404)
    pending = fetch_one(conn,
                        "SELECT approval_id FROM approval_requests WHERE change_type = 'UNFREEZE_WALLET' "
                        "AND target_id = %s AND status = 'PENDING'",
                        (account_id,))
    return render(request, "analyst/wallet.html",
                  {"account": account, "pending": pending,
                   "entries": recent_entries(conn, account_id)})


@router.post("/analyst/accounts/{account_id}/freeze")
def freeze(request: Request, account_id: int, conn=Depends(get_conn)):
    execute(conn, "UPDATE accounts SET status = 'FROZEN' WHERE account_id = %s "
                  "AND account_type = 'WALLET'", (account_id,))
    flash(request, "Wallet frozen.")
    return RedirectResponse(f"/analyst/accounts/{account_id}", status_code=303)


@router.post("/analyst/accounts/{account_id}/unfreeze")
def request_unfreeze(request: Request, account_id: int, reason: str = Form(""),
                     user: dict = Depends(require_staff), conn=Depends(get_conn)):
    reason = reason.strip() or "Unfreeze wallet"
    execute(conn,
            "INSERT INTO approval_requests (change_type, target_id, reason, requested_by) "
            "VALUES ('UNFREEZE_WALLET', %s, %s, %s)",
            (account_id, reason[:255], user["user_id"]))
    flash(request, "Unfreeze requested. A different staff member must approve it.")
    return RedirectResponse(f"/analyst/accounts/{account_id}", status_code=303)


@router.get("/analyst/transfers/{transfer_id}")
def transfer(request: Request, transfer_id: int, conn=Depends(get_conn)):
    t = fetch_one(conn, "SELECT * FROM v_transfer_details WHERE transfer_id = %s", (transfer_id,))
    if t is None:
        raise HTTPException(status_code=404)
    return render(request, "receipt.html", {"t": t, "sent": False})


@router.get("/analyst/rules")
def rules(request: Request, conn=Depends(get_conn)):
    rows = fetch_all(conn, "SELECT * FROM fraud_rules ORDER BY rule_id")
    return render(request, "analyst/rules.html", {"rules": rows})


@router.post("/analyst/rules/{rule_id}/toggle")
def toggle_rule(request: Request, rule_id: int, conn=Depends(get_conn)):
    execute(conn, "UPDATE fraud_rules SET is_active = NOT is_active WHERE rule_id = %s", (rule_id,))
    flash(request, "Rule updated.")
    return RedirectResponse("/analyst/rules", status_code=303)


@router.get("/analyst/ledger-check")
def ledger_check(request: Request, conn=Depends(get_conn)):
    total = fetch_one(conn, "SELECT COALESCE(SUM(amount), 0) AS n FROM ledger_entries")["n"]
    unbalanced = fetch_one(conn,
                           "SELECT COUNT(*) AS n FROM (SELECT transfer_id FROM ledger_entries "
                           "GROUP BY transfer_id HAVING SUM(amount) <> 0) x")["n"]
    wrong_balance = fetch_one(conn,
                              "SELECT COUNT(*) AS n FROM accounts a "
                              "LEFT JOIN (SELECT account_id, SUM(amount) AS total "
                              "           FROM ledger_entries GROUP BY account_id) l "
                              "ON l.account_id = a.account_id "
                              "WHERE a.balance <> COALESCE(l.total, 0)")["n"]
    checks = [
        ("All ledger entries add up to zero", total),
        ("Transfers whose lines don't add up to zero", unbalanced),
        ("Accounts whose balance differs from the ledger", wrong_balance),
    ]
    return render(request, "analyst/ledger_check.html",
                  {"checks": checks, "all_pass": all(value == 0 for _, value in checks)})


# maker-checker: one staff member asks, a different one approves
@router.get("/approvals")
def approvals(request: Request, conn=Depends(get_conn)):
    rows = fetch_all(
        conn,
        "SELECT r.*, u.full_name AS requested_by_name, "
        "       a.account_no, tu.full_name AS target_name "
        "FROM approval_requests r "
        "JOIN users u ON u.user_id = r.requested_by "
        "LEFT JOIN accounts a ON r.change_type = 'UNFREEZE_WALLET' AND a.account_id = r.target_id "
        "LEFT JOIN users tu ON tu.user_id = IF(r.change_type = 'CHANGE_ROLE', r.target_id, a.user_id) "
        "WHERE r.status = 'PENDING' ORDER BY r.requested_at")
    return render(request, "approvals/queue.html", {"requests": rows})


@router.post("/approvals/{approval_id}")
def decide(request: Request, approval_id: int, decision: str = Form(""), note: str = Form(""),
           user: dict = Depends(require_staff), conn=Depends(get_conn)):
    req = fetch_one(conn, "SELECT * FROM approval_requests WHERE approval_id = %s AND status = 'PENDING'",
                    (approval_id,))
    if req is None:
        raise HTTPException(status_code=404, detail="Request not found or already decided.")
    if req["requested_by"] == user["user_id"]:
        raise HTTPException(status_code=403, detail="A different person must decide your request.")
    if req["change_type"] == "CHANGE_ROLE" and user["role"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Only an admin can approve a role change.")

    status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    conn.start_transaction()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE approval_requests SET status = %s, decided_by = %s, decided_at = NOW(6), "
                    "decision_note = %s WHERE approval_id = %s AND status = 'PENDING'",
                    (status, user["user_id"], note.strip() or None, approval_id))
        # 0 rows: someone else decided it after we read it, so apply nothing
        if cur.rowcount == 0:
            raise HTTPException(status_code=409, detail="Someone else already decided this request.")
        if status == "APPROVED" and req["change_type"] == "UNFREEZE_WALLET":
            cur.execute("UPDATE accounts SET status = 'ACTIVE' WHERE account_id = %s", (req["target_id"],))
        if status == "APPROVED" and req["change_type"] == "CHANGE_ROLE":
            cur.execute("UPDATE users SET role = %s WHERE user_id = %s", (req["new_value"], req["target_id"]))
        cur.close()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    flash(request, f"Request #{approval_id} {status.lower()}.")
    return RedirectResponse("/approvals", status_code=303)
