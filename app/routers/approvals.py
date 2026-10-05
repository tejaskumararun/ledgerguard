"""Maker-checker: filing change requests, the approvals queue and decisions.
The maker and the checker always come from the session (rule 3). The pages
hide buttons people can't use, but the real guard is sp_decide_change (5044
own request, 5041 admin only) and, behind it, the chk_approvals_four_eyes CHECK."""
import mysql.connector
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.db import call_decide_change, call_request_change, fetch_all, get_conn, user_message
from app.security import require_staff, safe_back, verify_csrf
from app.templating import flash, render

router = APIRouter(dependencies=[Depends(require_staff)])

CHANGE_LABELS = {
    "UNFREEZE_WALLET": "Unfreeze wallet",
    "REVERSE_TRANSFER": "Reverse payment",
    "UPDATE_RULE": "Change fraud rule",
    "UPDATE_POLICY": "Change policy",
    "CHANGE_ROLE": "Change role",
}
ADMIN_ONLY = ("UPDATE_POLICY", "CHANGE_ROLE")       # an admin must approve these
REASON_MAX = NOTE_MAX = 255                          # VARCHAR(255) columns


# -- filing a request (the maker) --------------------------------------------------

@router.post("/requests", dependencies=[Depends(verify_csrf)])
def file_request(request: Request, change_type: str = Form(""), target_id: int = Form(0),
                 reason: str = Form(""), back: str = Form(""),
                 user: dict = Depends(require_staff), conn=Depends(get_conn)):
    """Unfreeze and reversal requests, from the wallet, alert and transfer pages.
    Rule, policy and role changes have their own pages with field checks."""
    default = (f"/analyst/accounts/{target_id}" if change_type == "UNFREEZE_WALLET"
               else f"/analyst/transfers/{target_id}")
    back = safe_back(back, default)
    reason = reason.strip()
    if change_type not in ("UNFREEZE_WALLET", "REVERSE_TRANSFER"):
        flash(request, "Choose an unfreeze or a reversal.", "error")
        return RedirectResponse(back, status_code=303)
    if len(reason) > REASON_MAX:
        flash(request, f"Keep the reason to {REASON_MAX} characters.", "error")
        return RedirectResponse(back, status_code=303)
    # The procedure checks the rest: a reason (5040), a frozen wallet (5049),
    # a payment not reversed or already waiting (5045), the target exists (5047)
    try:
        approval_id = call_request_change(conn, user["user_id"], change_type, target_id,
                                          None, None, reason)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        flash(request, message, "error")
        return RedirectResponse(back, status_code=303)
    flash(request, f"Request #{approval_id} filed. A different analyst or admin must approve it.")
    return RedirectResponse("/approvals", status_code=303)


# -- the queue and decisions (the checker) -------------------------------------------

# target_id names a wallet, a transfer, a rule, a policy or a user depending
# on change_type (so it can't be a foreign key): one conditional LEFT JOIN per
# kind resolves it. Shared by the queue and the history; each adds its own
# fixed WHERE and ORDER BY (constants, never user input).
REQUESTS_SQL = (
    "SELECT r.approval_id, r.change_type, r.target_id, r.field_name, r.new_value, r.reason, "
    "       r.status, r.requested_by, r.requested_at, rq.full_name AS requested_by_name, "
    "       r.decided_at, r.decision_note, ck.full_name AS decided_by_name, "
    "       wa.account_no AS wallet_no, wu.full_name AS wallet_owner, wa.status AS wallet_status, "
    "       td.amount AS t_amount, td.from_name AS t_from, td.to_name AS t_to, "
    "       td.created_at AS t_created, td.note AS t_note, rv.transfer_id AS reversal_id, "
    "       fr.rule_name, pol.policy_code, pol.policy_value, pol.unit AS policy_unit, "
    "       tu.full_name AS target_user, tu.role AS target_role "
    "FROM approval_requests r "
    "JOIN users rq ON rq.user_id = r.requested_by "
    "LEFT JOIN users ck ON ck.user_id = r.decided_by "
    "LEFT JOIN accounts wa ON r.change_type = 'UNFREEZE_WALLET' AND wa.account_id = r.target_id "
    "LEFT JOIN users wu ON wu.user_id = wa.user_id "
    "LEFT JOIN v_transfer_details td "
    "       ON r.change_type = 'REVERSE_TRANSFER' AND td.transfer_id = r.target_id "
    "LEFT JOIN transfers rv "
    "       ON r.change_type = 'REVERSE_TRANSFER' AND rv.reverses_transfer_id = r.target_id "
    "LEFT JOIN fraud_rules fr ON r.change_type = 'UPDATE_RULE' AND fr.rule_id = r.target_id "
    "LEFT JOIN policies pol ON r.change_type = 'UPDATE_POLICY' AND pol.policy_id = r.target_id "
    "LEFT JOIN users tu ON r.change_type = 'CHANGE_ROLE' AND tu.user_id = r.target_id ")
HISTORY_LIMIT = 100


def pending_requests(conn, user) -> list[dict]:
    """Pending requests, oldest first, with what this user may do to each."""
    rows = fetch_all(conn, REQUESTS_SQL + "WHERE r.status = 'PENDING' "
                                          "ORDER BY r.requested_at, r.approval_id")
    # The current value of a rule setting, for "5 -> 4". field_name is one of
    # six columns the procedure allowed, so pick it from a fetched row in Python
    # rather than building SQL from it.
    rules = {r["rule_id"]: r for r in fetch_all(conn, "SELECT * FROM fraud_rules")}
    for row in rows:
        own = row["requested_by"] == user["user_id"]
        row["can_reject"] = not own
        row["can_approve"] = not own and (row["change_type"] not in ADMIN_ONLY or user["role"] == "ADMIN")
        if row["change_type"] == "UPDATE_RULE" and row["target_id"] in rules:
            row["current_value"] = rules[row["target_id"]].get(row["field_name"])
    return rows


def approvals_page(request, conn, user, status_code=200, **context):
    return render(request, "approvals/queue.html",
                  {"requests": pending_requests(conn, user), "labels": CHANGE_LABELS, **context},
                  status_code=status_code)


@router.get("/approvals")
def approvals(request: Request, user: dict = Depends(require_staff), conn=Depends(get_conn)):
    return approvals_page(request, conn, user)


@router.get("/approvals/history")
def history(request: Request, conn=Depends(get_conn)):
    """Decided requests, newest first, with maker, checker and note."""
    rows = fetch_all(conn, REQUESTS_SQL + "WHERE r.status <> 'PENDING' "
                                          "ORDER BY r.decided_at DESC, r.approval_id DESC "
                                          "LIMIT %s",
                     (HISTORY_LIMIT,))
    return render(request, "approvals/history.html",
                  {"requests": rows, "labels": CHANGE_LABELS, "limit": HISTORY_LIMIT})


@router.post("/approvals/{approval_id}", dependencies=[Depends(verify_csrf)])
def decide(request: Request, approval_id: int, decision: str = Form(""), note: str = Form(""),
           user: dict = Depends(require_staff), conn=Depends(get_conn)):
    note = note.strip()
    if len(note) > NOTE_MAX:
        return approvals_page(request, conn, user, 400,
                              error=f"Keep the note to {NOTE_MAX} characters.")
    # Approval applies the change in the same transaction as the decision
    try:
        result_id = call_decide_change(conn, approval_id, user["user_id"], decision, note or None)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        return approvals_page(request, conn, user, status, error=message)

    if decision == "REJECT":
        flash(request, f"Request #{approval_id} rejected. Nothing was changed.")
    elif result_id is not None:
        flash(request, f"Request #{approval_id} approved. The payment was reversed as transfer {result_id}.",
              href=f"/analyst/transfers/{result_id}")
    else:
        flash(request, f"Request #{approval_id} approved and applied.")
    return RedirectResponse("/approvals", status_code=303)
